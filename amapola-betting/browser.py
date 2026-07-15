# browser.py
# ─────────────────────────────────────────────────────────────
# Chrome driver creation, login, JS-based API calls
# ─────────────────────────────────────────────────────────────

import base64
import json
import os
import platform
import re
import subprocess
import sys
import time
import warnings

import undetected_chromedriver as uc
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from config import LOGIN_URL, MAIN_URL, USERNAME, PASSWORD

warnings.filterwarnings("ignore", category=ResourceWarning)


def decode_jwt_claims(token):
    """Return the JWT payload claims as a dict, or None if not decodable.
    Read-only and never raises — the signature segment is ignored, so no secret
    or verification is needed just to read claims like `exp`."""
    try:
        if not token or token.count(".") < 2:
            return None
        seg = token.split(".")[1]
        seg += "=" * (-len(seg) % 4)
        return json.loads(base64.urlsafe_b64decode(seg))
    except Exception:
        return None


def token_seconds_remaining(token, now=None):
    """Seconds until the token's `exp` claim (negative if already expired), or
    None if there's no usable exp. Never raises."""
    claims = decode_jwt_claims(token)
    if not claims:
        return None
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)):
        return None
    return int(exp) - int(now if now is not None else time.time())


def log_token_claims(token, where=""):
    """Read-only token-probe: decode the JWT payload and log ONLY the claims
    (never the raw signed token — it's a live bearer credential). The book uses
    abbreviated claim names, so we also flag any value that looks like a unix
    timestamp and show seconds-from-now for each. Never raises."""
    tag = f" {where}" if where else ""
    try:
        claims = decode_jwt_claims(token)
        if claims is None:
            print(f"🔑 [token-probe]{tag} not a JWT / undecodable", flush=True)
            return
        now = int(time.time())
        ts_like = {k: v for k, v in claims.items()
                   if isinstance(v, (int, float)) and 1_000_000_000 < v < 20_000_000_000}
        secs_from_now = {k: int(v) - now for k, v in ts_like.items()}
        print(
            f"🔑 [token-probe]{tag} claim_keys={sorted(claims.keys())} "
            f"claims={json.dumps(claims, default=str)} "
            f"ts_like={ts_like} secs_from_now={secs_from_now} now={now}",
            flush=True,
        )
    except Exception as exc:
        print(f"🔑 [token-probe]{tag} decode failed: {exc}", flush=True)


def probe_token_rotation(driver, current_token, url):
    """READ-ONLY diagnostic (never mutates state, never raises).

    Tests the one hypothesis left for early `SessionExpired`-with-valid-JWT (no
    concurrent login): that betamapola rotates the session token during normal
    use and we keep pinning the stale login token. Calls `url` (a session-gated
    endpoint, e.g. GetOpenPlays) with the current Bearer token and inspects the
    RESPONSE — all headers (same-origin, so fully readable), the body, and
    document.cookie — for a JWT that differs from `current_token` with a NEWER
    `exp`. If one appears, the book is handing us a fresh token we're discarding,
    and adopting it would prevent the early expiry. Emits `🔁 [token-rotation]`.
    """
    try:
        script = """
            const token = arguments[0];
            const url = arguments[1];
            return fetch(url, {
                method: "POST",
                credentials: "include",
                headers: {
                    "Accept": "application/json, text/plain, */*",
                    "Content-Type": "application/json",
                    "Authorization": "Bearer " + token
                },
                body: "{}"
            })
            .then(res => res.text().then(body => JSON.stringify({
                status: res.status,
                headers: Array.from(res.headers.entries()),
                body: body,
                cookie: (typeof document !== "undefined" ? (document.cookie || "") : "")
            })))
            .catch(err => JSON.stringify({error: err.toString()}));
        """
        raw = driver.execute_script(script, current_token, url)
        result = json.loads(raw)
        if result.get("error"):
            print(f"🔁 [token-rotation] probe fetch error (ignored): "
                  f"{str(result['error'])[:120]}", flush=True)
            return

        cur_claims = decode_jwt_claims(current_token) or {}
        cur_exp = cur_claims.get("exp")

        # Candidate JWTs from response headers, then body + cookie.
        candidates = []  # (where, token)
        for pair in (result.get("headers") or []):
            try:
                k, v = pair
            except Exception:
                continue
            if isinstance(v, str) and "eyJ" in v:
                candidates.append((f"resp-header:{k}", v.split("Bearer ")[-1].strip()))
        blob = f"{result.get('body') or ''} {result.get('cookie') or ''}"
        for m in re.findall(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", blob):
            candidates.append(("resp-body/cookie", m))

        if not candidates:
            print(f"🔁 [token-rotation] status={result.get('status')} — no JWT in "
                  f"response headers/body/cookie (no rotation surfaced)", flush=True)
            return

        rotation_found = False
        for where, tok in candidates:
            claims = decode_jwt_claims(tok)
            if not claims:
                continue
            exp = claims.get("exp")
            same = (tok == current_token)
            newer = (isinstance(exp, (int, float)) and isinstance(cur_exp, (int, float))
                     and exp > cur_exp)
            if newer and not same:
                rotation_found = True
            print(f"🔁 [token-rotation] {where} exp={exp} cur_exp={cur_exp} "
                  f"same_as_pinned={same} newer_than_pinned={newer}", flush=True)

        if rotation_found:
            print("🔁 [token-rotation] ⚠️ ROTATION CONFIRMED — betamapola returned a token "
                  "NEWER than the one we pin; we are discarding a rotated session token. "
                  "Adopting it would prevent the early SessionExpired.", flush=True)
    except Exception as e:
        print(f"🔁 [token-rotation] probe crashed (ignored): {e}", flush=True)


# ═══════════════════════════════════════════════════════════════
#  CHROME VERSION DETECTION
# ═══════════════════════════════════════════════════════════════

_cached_chrome_version = None


def get_chrome_major_version():
    global _cached_chrome_version
    if _cached_chrome_version is not None:
        return _cached_chrome_version

    system = platform.system()

    if system == "Windows":
        try:
            cmd = r'reg query "HKEY_CURRENT_USER\Software\Google\Chrome\BLBeacon" /v version'
            output = subprocess.check_output(cmd, shell=True, stderr=subprocess.DEVNULL)
            version = output.decode().strip().split()[-1]
            print(f"Detected Chrome version: {version}")
            _cached_chrome_version = int(version.split(".")[0])
            return _cached_chrome_version
        except Exception:
            raise RuntimeError("Chrome not found on Windows")

    elif system == "Linux":
        try:
            output = subprocess.check_output(
                ["google-chrome", "--version"], stderr=subprocess.DEVNULL
            ).decode()
            version = re.search(r"(\d+)\.", output).group(1)
            print(f"Detected Chrome version: {output.strip()}")
            _cached_chrome_version = int(version)
            return _cached_chrome_version
        except Exception:
            raise RuntimeError("Google Chrome not found on Linux")

    else:
        raise RuntimeError(f"Unsupported OS: {system}")


# ═══════════════════════════════════════════════════════════════
#  CHROME OPTIONS
# ═══════════════════════════════════════════════════════════════

def make_options(download_folder=None, headless=True):
    if download_folder is None:
        download_folder = os.getcwd()

    opts = uc.ChromeOptions()
    user_agent = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
    opts.add_argument(f"--user-agent={user_agent}")
    opts.add_argument("--lang=en-US,en")
    opts.add_argument("--start-maximized")
    opts.add_argument("--disable-blink-features=AutomationControlled")
    opts.add_argument("--disable-infobars")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument("--use-fake-ui-for-media-stream")
    opts.add_argument("--allow-file-access-from-files")
    opts.add_argument("--autoplay-policy=no-user-gesture-required")
    opts.add_argument("--enable-experimental-web-platform-features")
    opts.add_argument("--disable-background-timer-throttling")
    opts.add_argument("--disable-backgrounding-occluded-windows")
    opts.add_argument("--disable-renderer-backgrounding")

    if headless:
        opts.add_argument("--headless=new")

    prefs = {
        "download.default_directory": download_folder,
        "download.prompt_for_download": False,
        "download.directory_upgrade": True,
        "safebrowsing.enabled": True,
        "profile.default_content_setting_values.automatic_downloads": 1,
        "profile.managed_default_content_settings.images": 2,
    }
    opts.add_experimental_option("prefs", prefs)
    opts.set_capability("goog:loggingPrefs", {"performance": "ALL"})
    return opts


# ═══════════════════════════════════════════════════════════════
#  JWT TOKEN EXTRACTION
# ═══════════════════════════════════════════════════════════════

def extract_jwt_from_network_logs(driver):
    """Extract JWT token from Chrome performance/network logs."""
    token = None
    logs = driver.get_log("performance")

    for entry in logs:
        try:
            log_msg = json.loads(entry["message"])["message"]

            if log_msg["method"] == "Network.requestWillBeSent":
                headers = log_msg["params"]["request"].get("headers", {})
                auth = headers.get("Authorization", "")
                if auth.startswith("Bearer ") and "eyJ" in auth:
                    token = auth.replace("Bearer ", "")
                    break

            if log_msg["method"] == "Network.responseReceived":
                url = log_msg["params"]["response"].get("url", "")
                if any(kw in url.lower() for kw in ("login", "auth", "token")):
                    request_id = log_msg["params"]["requestId"]
                    try:
                        body = driver.execute_cdp_cmd(
                            "Network.getResponseBody", {"requestId": request_id}
                        )
                        body_text = body.get("body", "")
                        if "eyJ" in body_text:
                            try:
                                body_json = json.loads(body_text)
                                for key in ("token", "Token", "access_token",
                                            "accessToken", "jwt", "id_token"):
                                    if key in body_json and "eyJ" in str(body_json[key]):
                                        token = body_json[key]
                                        break
                                if not token and isinstance(body_json, str) and "eyJ" in body_json:
                                    token = body_json
                            except json.JSONDecodeError:
                                if body_text.startswith("eyJ"):
                                    token = body_text.strip()
                    except Exception:
                        pass

            if token:
                break
        except Exception:
            continue

    # Fallback: cookies
    if not token:
        for cookie in driver.get_cookies():
            if "eyJ" in str(cookie.get("value", "")):
                token = cookie["value"]
                break

    return token


# ═══════════════════════════════════════════════════════════════
#  wGBS EXTRACTION — read live fingerprint token from the page
# ═══════════════════════════════════════════════════════════════

def extract_wgbs(driver):
    """
    Extract the wGBS token from the live browser session.

    wGBS is generated by the AngularJS app via: Math.random() * (70 - 1) + 1
    It is stored in the $ticketService.Ticket.wGBS property and sent with
    AddToWager and ProcessTicket API calls.

    Strategy:
      1. Try to read it from the AngularJS service scope (most reliable)
      2. Try JS global variables
      3. Fallback: generate a random value matching the same formula

    Never scan network logs for a wGBS: any value found there has already
    been sent to the server, and GBS rejects a consumed slip token with
    "Wager already processed." (2026-07-15 GSV@IND miss — the F5-retry
    resurrected the exact wGBS the failed ProcessTicket had consumed).
    A fresh random is always safe: the site itself generates wGBS as
    Math.random() * (70 - 1) + 1 per page load.
    """
    import random

    # ── Method 1: Extract from AngularJS $ticketService (most reliable) ──
    angular_expressions = [
        # Access via AngularJS injector
        """
        try {
            var injector = angular.element(document.body).injector();
            if (injector) {
                var ts = injector.get('$ticketService');
                if (ts && ts.Ticket && ts.Ticket.wGBS) return ts.Ticket.wGBS;
            }
        } catch(e) {}
        return null;
        """,
        # Access via scope on a known element
        """
        try {
            var scope = angular.element(document.querySelector('[ng-app]')).scope();
            if (scope) {
                var injector = angular.element(document.body).injector();
                var ts = injector.get('$ticketService');
                if (ts && ts.Ticket && ts.Ticket.wGBS) return ts.Ticket.wGBS;
            }
        } catch(e) {}
        return null;
        """,
        # Try root scope broadcast approach
        """
        try {
            var el = document.querySelector('[ng-controller]') || document.querySelector('[ng-app]') || document.body;
            var scope = angular.element(el).scope();
            if (scope && scope.$root) {
                var injector = angular.element(el).injector();
                if (injector) {
                    var ts = injector.get('$ticketService');
                    if (ts && ts.Ticket && typeof ts.Ticket.wGBS === 'number') return ts.Ticket.wGBS;
                }
            }
        } catch(e) {}
        return null;
        """,
    ]

    for i, expr in enumerate(angular_expressions):
        try:
            val = driver.execute_script(expr)
            if val is not None:
                result = float(val)
                if result > 0:
                    print(f"✅ wGBS extracted from AngularJS scope (method {i+1}): {result}")
                    return result
        except Exception:
            pass

    # ── Method 2: Try JS global variables ──
    global_candidates = [
        "window.wGBS",
        "window.GBS",
        "window.wgbs",
        "window._wGBS",
        "typeof wGBS !== 'undefined' ? wGBS : undefined",
    ]

    for expr in global_candidates:
        try:
            val = driver.execute_script(f"return {expr};")
            if val is not None:
                result = float(val)
                if result > 0:
                    print(f"✅ wGBS extracted from JS global ({expr}): {result}")
                    return result
        except Exception:
            pass

    # ── Method 3: Generate random wGBS matching the site's formula ──
    # The site uses: Math.random() * (70 - 1) + 1  → random float between 1 and 70
    fallback_wgbs = random.random() * 69 + 1
    print(f"⚠️ wGBS not found in browser — generated random fallback: {fallback_wgbs}")
    return fallback_wgbs


# ═══════════════════════════════════════════════════════════════
#  LOGIN — driver stays alive forever
# ═══════════════════════════════════════════════════════════════

def create_driver(headless=True, max_retries=10):
    """
    Create Chrome driver, log into Amapola, extract JWT.
    Returns (driver, token).
    """
    chrome_version = get_chrome_major_version()

    for attempt in range(1, max_retries + 1):
        driver = None
        try:
            print(f"🔄 Login attempt {attempt}/{max_retries}...")
            options = make_options(headless=headless)
            driver = uc.Chrome(options=options, version_main=chrome_version)
            wait = WebDriverWait(driver, 45)

            print("🌐 Opening Amapola...")
            driver.get(LOGIN_URL)
            print("[*] Website opened")
            time.sleep(0.5)

            username_input = wait.until(
                EC.visibility_of_element_located((By.ID, "account"))
            )
            username_input.clear()
            username_input.send_keys(USERNAME)
            print("[*] Username entered")

            password_input = driver.find_element(By.ID, "password")
            password_input.clear()
            password_input.send_keys(PASSWORD)
            print("[*] Password entered")

            submit_btn = driver.find_element(By.ID, "LogInAccount")
            driver.execute_script("arguments[0].click();", submit_btn)
            print("[*] Login submitted")
            time.sleep(1.5)

            print("[*] Extracting JWT token from network logs...")
            token = extract_jwt_from_network_logs(driver)

            if not token:
                raise RuntimeError("JWT Token not found after login!")

            print(f"✅ Login successful! Token: {token[:50]}...")
            log_token_claims(token, where="full-login")

            # ── Capture wGBS right after login while page & logs are fresh ──
            # print("[*] Extracting wGBS fingerprint...")
            # wgbs = extract_wgbs(driver)
            # if wgbs is None:
            #     # Navigate to sports page and retry — JS globals may load later
            #     print("[*] wGBS not found yet — navigating to main page and retrying...")
            #     try:
            #         driver.get(MAIN_URL)
            #         time.sleep(3)
            #         wgbs = extract_wgbs(driver)
            #     except Exception as nav_e:
            #         print(f"⚠️ Navigation retry for wGBS failed: {nav_e}")
            #
            # if wgbs is not None:
            #     print(f"✅ wGBS captured at login: {wgbs}")
            # else:
            #     print("⚠️ wGBS not found at login — bets will omit this field")

            print("✅ Driver kept alive for all future API calls. (Amapola)")
            return driver, token

        except Exception as e:
            print(f"❌ Login attempt {attempt} failed: {str(e)[:100]}")

            if attempt >= 3:
                print("💀 3 consecutive login failures — force killing process for Docker restart...")
                sys.stdout.flush()
                sys.stderr.flush()
                os._exit(1)

            if driver:
                try:
                    driver.quit()
                except Exception:
                    pass

            if attempt < max_retries:
                wait_time = attempt * 10
                print(f"⏳ Waiting {wait_time}s before retry...")
                time.sleep(wait_time)
            else:
                raise RuntimeError(f"Failed to login after {max_retries} attempts")


# ═══════════════════════════════════════════════════════════════
#  API CALL — executed inside the live browser
# ═══════════════════════════════════════════════════════════════

def call_api_with_driver(driver, token, url, payload):
    """Make an API call via the browser's JS fetch()."""
    try:
        current_url = driver.current_url
        if "betamapola.com" not in current_url:
            print(f"⚠️ Driver on wrong page ({current_url[:60]}) — navigating to MAIN_URL")
            driver.get(MAIN_URL)
            time.sleep(1)
    except Exception as nav_err:
        raise RuntimeError(f"AUTH_EXPIRED: driver navigation failed - {str(nav_err)[:80]}")

    payload_json = json.dumps(payload)

    script = """
        const token = arguments[0];
        const payloadData = arguments[1];

        return fetch("%s", {
            method: "POST",
            credentials: "include",
            headers: {
                "Accept": "application/json, text/plain, */*",
                "Content-Type": "application/json",
                "Authorization": "Bearer " + token
            },
            body: payloadData
        })
        .then(res => {
            const status = res.status;
            return res.text().then(text => JSON.stringify({status: status, body: text}));
        })
        .catch(err => JSON.stringify({status: 0, error: err.toString()}));
    """ % url

    try:
        result_json = driver.execute_script(script, token, payload_json)
        result = json.loads(result_json)

        status = result.get("status", 0)
        body = result.get("body", "")
        error = result.get("error", "")

        if error:
            print(f"⚠️ JS fetch error: {error}")
            raise RuntimeError("AUTH_EXPIRED")
        if status in (401, 403):
            raise RuntimeError("AUTH_EXPIRED")
        if status == 500:
            print(f"❌ SERVER_500 response body: {body[:2000]}")
            raise RuntimeError("SERVER_500")
        if status == 0:
            raise RuntimeError("AUTH_EXPIRED")

        return status, body

    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError(f"AUTH_EXPIRED: driver error - {str(e)[:100]}")


def refresh_page(driver):
    """
    Refresh the current page (equivalent to F5) to clear dirty server-side
    wager state (e.g. after WagerLimitTime TIMEOUT).

    If a POST resubmission alert appears ("Do you want to continue?"),
    it is automatically accepted.

    Instead of blind sleeps, this polls for the SPA to finish reloading
    (document.readyState + Angular injector available), which typically
    resolves in ~0.2–0.4s versus the previous fixed ~2s.
    """
    from selenium.common.exceptions import UnexpectedAlertPresentException
    from selenium.webdriver.common.alert import Alert

    def _accept_any_alert():
        # Auto-accept the POST resubmission dialog if present (non-blocking).
        try:
            alert = Alert(driver)
            txt = alert.text
            print(f"⚠️ Alert detected: '{txt[:80]}' — accepting")
            alert.accept()
            return True
        except Exception:
            return False

    try:
        print("🔄 Refreshing page (F5)...")
        driver.refresh()
        _accept_any_alert()

        # Poll for SPA readiness rather than sleeping a fixed interval.
        deadline = time.time() + 5
        ready = False
        while time.time() < deadline:
            try:
                rs = driver.execute_script("return document.readyState")
                ng = driver.execute_script(
                    "try { return !!(window.angular && "
                    "angular.element(document.body).injector()); } catch(e){ return false; }"
                )
                if rs == "complete" and ng:
                    ready = True
                    break
            except UnexpectedAlertPresentException:
                _accept_any_alert()
            except Exception:
                pass
            time.sleep(0.1)

        if not ready:
            # Readiness never confirmed — short fixed settle as a safety net.
            time.sleep(0.5)

        # The injector comes up before $ticketService populates Ticket.wGBS;
        # extracting wGBS in that gap used to fall through to unsafe fallbacks
        # (2026-07-15: the network-log scan returned a consumed token). Give the
        # ticket service up to 2s to publish a fresh wGBS before returning.
        wgbs_deadline = time.time() + 2
        while time.time() < wgbs_deadline:
            try:
                has_wgbs = driver.execute_script(
                    "try { var ts = angular.element(document.body).injector()"
                    ".get('$ticketService'); return !!(ts && ts.Ticket && "
                    "ts.Ticket.wGBS > 0); } catch(e){ return false; }"
                )
                if has_wgbs:
                    break
            except UnexpectedAlertPresentException:
                _accept_any_alert()
            except Exception:
                pass
            time.sleep(0.1)

        print("✅ Page refreshed — wager session cleared")
        return True
    except Exception as e:
        print(f"❌ Page refresh failed: {e}")
        return False


def timed_call_api(driver, token, url, payload):
    """Call API and return (status_code, response_text, duration_seconds)."""
    start = time.time()
    status, text = call_api_with_driver(driver, token, url, payload)
    return status, text, time.time() - start