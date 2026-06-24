# browser.py
# ─────────────────────────────────────────────────────────────
# Chrome driver creation, login, JS-based API calls
# ─────────────────────────────────────────────────────────────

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


# ═══════════════════════════════════════════════════════════════
#  CHROME VERSION DETECTION
# ═══════════════════════════════════════════════════════════════

def get_chrome_major_version():
    system = platform.system()

    if system == "Windows":
        try:
            cmd = r'reg query "HKEY_CURRENT_USER\Software\Google\Chrome\BLBeacon" /v version'
            output = subprocess.check_output(cmd, shell=True, stderr=subprocess.DEVNULL)
            version = output.decode().strip().split()[-1]
            major = int(version.split(".")[0])
            print(f"Detected Chrome version: {version}")
            return major
        except Exception:
            raise RuntimeError("Chrome not found on Windows")

    elif system == "Linux":
        try:
            output = subprocess.check_output(
                ["google-chrome", "--version"], stderr=subprocess.DEVNULL
            ).decode()
            version = re.search(r"(\d+)\.", output).group(1)
            print(f"Detected Chrome version: {output.strip()}")
            return int(version)
        except Exception:
            raise RuntimeError("Google Chrome not found on Linux")

    elif system == "Darwin":
        try:
            output = subprocess.check_output(
                ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "--version"],
                stderr=subprocess.DEVNULL,
            ).decode()
            version = re.search(r"(\d+)\.", output).group(1)
            print(f"Detected Chrome version: {output.strip()}")
            return int(version)
        except Exception:
            raise RuntimeError("Google Chrome not found on macOS")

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
        "Chrome/147.0.0.0 Safari/537.36"
    )
    opts.add_argument(f"--user-agent={user_agent}")
    opts.add_argument("--lang=en-US,en")
    opts.add_argument("--disable-blink-features=AutomationControlled")
    opts.add_argument("--disable-infobars")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument("--disable-background-timer-throttling")
    opts.add_argument("--disable-backgrounding-occluded-windows")
    opts.add_argument("--disable-renderer-backgrounding")

    # ── Speed optimizations ──
    opts.add_argument("--disable-gpu")
    opts.add_argument("--disable-extensions")
    opts.add_argument("--disable-default-apps")
    opts.add_argument("--disable-popup-blocking")
    opts.add_argument("--disable-translate")
    opts.add_argument("--disable-sync")
    opts.add_argument("--no-first-run")
    opts.add_argument("--dns-prefetch-disable")

    if headless:
        opts.add_argument("--headless=new")

    prefs = {
        "download.default_directory": download_folder,
        "download.prompt_for_download": False,
        "download.directory_upgrade": True,
        "safebrowsing.enabled": False,
        "profile.default_content_setting_values.automatic_downloads": 1,
        "profile.managed_default_content_settings.images": 2,
        "profile.managed_default_content_settings.stylesheets": 2,
        "profile.managed_default_content_settings.fonts": 2,
    }
    opts.add_experimental_option("prefs", prefs)
    opts.set_capability("goog:loggingPrefs", {"performance": "ALL"})

    return opts


# ═══════════════════════════════════════════════════════════════
#  USER ID EXTRACTION
# ═══════════════════════════════════════════════════════════════

def extract_user_id(driver):
    """Try to extract the Sports411 user ID from the page JS state."""
    js_attempts = [
        "return window.UserInfo && window.UserInfo.UserId",
        "return window.userId",
        "return window.user && window.user.id",
        "return window.__USER_ID__",
        "return window.__STORE__ && window.__STORE__.user && window.__STORE__.user.id",
        "return window.account && window.account.UserId",
        "return window.PlayerInfo && window.PlayerInfo.UserId",
    ]
    for js in js_attempts:
        try:
            result = driver.execute_script(js)
            if result:
                print(f"✅ Extracted UserId: {result}")
                return str(result)
        except Exception:
            pass
    print("⚠️ Could not auto-extract UserId — using config value")
    return None


def get_session_id(driver):
    """Get the ASP.NET session ID from cookies."""
    try:
        cookie = driver.get_cookie("ASP_NET_SessionId")
        return cookie["value"] if cookie else ""
    except Exception:
        return ""


# ═══════════════════════════════════════════════════════════════
#  LOGIN — driver stays alive forever
# ═══════════════════════════════════════════════════════════════

_cached_chrome_version = None


def create_driver(headless=True, max_retries=10):
    """
    Creates a Chrome driver, logs in to Sports411, and returns the LIVE driver.
    The driver is NEVER closed after login — it must stay open so that
    all subsequent API calls reuse the same authenticated browser session.
    """
    global _cached_chrome_version

    if _cached_chrome_version is None:
        _cached_chrome_version = get_chrome_major_version()
    chrome_version = _cached_chrome_version

    for attempt in range(1, max_retries + 1):
        driver = None
        try:
            print(f"🔄 Login attempt {attempt}/{max_retries}...")
            options = make_options(headless=headless)
            driver = uc.Chrome(options=options, version_main=chrome_version)
            wait = WebDriverWait(driver, 20)

            print("🌐 Opening login page...")
            driver.get(LOGIN_URL)

            print("⏳ Waiting for Cloudflare challenge / page load...")
            time.sleep(0.5)

            # Handle outdated browser modal if it appears
            try:
                continue_btn = WebDriverWait(driver, 5).until(
                    EC.element_to_be_clickable((By.ID, "continueAnyway"))
                )
                print("⚠️ Outdated browser modal detected — clicking 'Continue Anyway'...")
                continue_btn.click()
                time.sleep(1)
            except Exception:
                pass  # Modal not present — proceed normally

            print("🔑 Entering credentials...")
            username_field = wait.until(EC.presence_of_element_located((By.ID, "account")))
            username_field.clear()
            username_field.send_keys(USERNAME)

            password_field = wait.until(EC.presence_of_element_located((By.ID, "password")))
            password_field.clear()
            password_field.send_keys(PASSWORD)

            # Find and click login button
            login_btn = None
            for selector in [
                "button[type='submit']",
                "input[type='submit']",
                "button.loginBtn",
                "button.login-btn",
                ".btn-login",
                "form button",
            ]:
                try:
                    login_btn = WebDriverWait(driver, 3).until(
                        EC.element_to_be_clickable((By.CSS_SELECTOR, selector))
                    )
                    break
                except Exception:
                    continue

            if login_btn is None:
                raise RuntimeError("Login button not found")

            login_btn.click()

            print("⏳ Waiting for login redirect...")
            time.sleep(1)

            # Navigate to main sports page to ensure same-origin API calls work
            print(f"🌐 Navigating to main page: {MAIN_URL}")
            driver.get(MAIN_URL)
            time.sleep(0.5)

            # Handle outdated browser modal on main page too
            try:
                continue_btn = WebDriverWait(driver, 3).until(
                    EC.element_to_be_clickable((By.ID, "continueAnyway"))
                )
                print("⚠️ Outdated browser modal on main page — clicking 'Continue Anyway'...")
                continue_btn.click()
                time.sleep(1)
            except Exception:
                pass

            # Try to extract user ID from page
            extracted_id = extract_user_id(driver)
            if extracted_id:
                import session as _session
                _session.extracted_user_id = extracted_id

            print("✅ Login successful! Driver kept alive for all future API calls.")
            return driver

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
                print(f"⏳ Waiting 2s before retry...")
                time.sleep(2)
            else:
                raise RuntimeError(f"Failed to login after {max_retries} attempts")


# ═══════════════════════════════════════════════════════════════
#  API CALL — executed inside the live browser
# ═══════════════════════════════════════════════════════════════

def call_api_with_driver(driver, url, payload, extra_headers=None):
    """
    Makes an API call using the Selenium driver's JavaScript execution.
    This keeps the same session/cookies as the logged-in browser — no
    cookie extraction or requests.Session involved.
    extra_headers: optional dict of additional HTTP headers (e.g. {"rtqname": "..."})
    """
    try:
        current_url = driver.current_url
        if "be.sports411.ag" not in current_url:
            print(f"⚠️ Driver on wrong page ({current_url[:60]}) — navigating to MAIN_URL")
            driver.get(MAIN_URL)
            time.sleep(1)
        elif extra_headers and "rtqname" in extra_headers:
            # For bet placement, must be on game-lines page (not open-bets or other pages)
            if "/en/sports/" not in current_url:
                print(f"⚠️ Driver on non-game page for bet placement ({current_url[:60]}) — navigating to MAIN_URL")
                driver.get(MAIN_URL)
                time.sleep(1)
    except Exception as nav_err:
        raise RuntimeError(f"AUTH_EXPIRED: driver navigation failed - {str(nav_err)[:80]}")

    payload_json = json.dumps(payload)

    base_headers = {
        "accept": "application/json, text/plain, */*",
        "content-type": "application/json",
        "authorization": "",
    }
    if extra_headers:
        base_headers.update(extra_headers)
    headers_json = json.dumps(base_headers)

    script = f"""
    return await (async () => {{
        try {{
            const response = await fetch("{url}", {{
                method: "POST",
                headers: {headers_json},
                body: JSON.stringify({payload_json})
            }});

            const status = response.status;
            const text = await response.text();

            return JSON.stringify({{
                "status": status,
                "body": text
            }});
        }} catch (error) {{
            return JSON.stringify({{
                "status": 0,
                "error": error.toString()
            }});
        }}
    }})();
    """

    try:
        result_json = driver.execute_script(script)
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
            raise RuntimeError("SERVER_500")

        if status == 0:
            raise RuntimeError("AUTH_EXPIRED")

        return status, body

    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError(f"AUTH_EXPIRED: driver error - {str(e)[:100]}")


def extract_rtqname(driver):
    """
    Extract the rtQname from the browser's JavaScript betslip state.
    The website generates this value — we must use it, not make our own.
    Falls back to constructing one from session ID if extraction fails.
    """
    js_attempts = [
        # Try to find it in the betslip/store state
        "return window.__STORE__ && window.__STORE__.betslip && window.__STORE__.betslip.rtQname",
        "return window.__STORE__ && window.__STORE__.getState && window.__STORE__.getState().betslip && window.__STORE__.getState().betslip.rtQname",
        # Angular/Vue/React state
        "return window.__betslip__ && window.__betslip__.rtQname",
        "return window.betslipState && window.betslipState.rtQname",
        # Try to find it in any global variable
        "return window.rtQname",
        "return window.BetSlipRT && window.BetSlipRT.rtQname",
        "return window.BetSlipRTQname",
        # Search through Angular scope if available
        """
        try {
            var elements = document.querySelectorAll('[ng-controller], [data-ng-controller], .betslip, #betslip, [class*=betslip], [class*=BetSlip]');
            for (var i = 0; i < elements.length; i++) {
                var scope = angular.element(elements[i]).scope();
                if (scope) {
                    var found = JSON.stringify(scope).match(/BetSlipRTv4Topics_[^"]+/);
                    if (found) return found[0];
                }
            }
        } catch(e) {}
        return null;
        """,
        # Search SignalR connection for the topic
        """
        try {
            if (window.$ && window.$.signalR) {
                var hubs = window.$.signalR.hub;
                if (hubs && hubs.proxies) {
                    var str = JSON.stringify(hubs.proxies);
                    var match = str.match(/BetSlipRTv4Topics_[^"]+/);
                    if (match) return match[0];
                }
            }
        } catch(e) {}
        return null;
        """,
        # Search all window properties for the pattern
        """
        try {
            for (var key in window) {
                try {
                    var val = window[key];
                    if (typeof val === 'string' && val.indexOf('BetSlipRTv4Topics_') === 0) return val;
                    if (typeof val === 'object' && val !== null) {
                        var str = JSON.stringify(val);
                        if (str) {
                            var match = str.match(/BetSlipRTv4Topics_[^"]+/);
                            if (match) return match[0];
                        }
                    }
                } catch(e) {}
            }
        } catch(e) {}
        return null;
        """,
        # Check performance log entries for any prior SendBets request that contained rtQname
        """
        try {
            var entries = performance.getEntriesByType('resource');
            for (var i = entries.length - 1; i >= 0; i--) {
                if (entries[i].name.indexOf('SendBets') > -1 || entries[i].name.indexOf('SetRt') > -1) {
                    // Found a prior bet request — but we can't read the body from here
                    break;
                }
            }
        } catch(e) {}
        return null;
        """,
    ]

    for js in js_attempts:
        try:
            result = driver.execute_script(js)
            if result and "BetSlipRTv4Topics_" in str(result):
                print(f"✅ Extracted rtQname from browser: {result}")
                return str(result)
        except Exception:
            pass

    # Intercept approach: hook into fetch/XHR to capture rtQname from next network request
    # This won't help for the first call, so we use it as a last resort
    print("⚠️ Could not extract rtQname from browser JS state")
    return None


def timed_call_api(driver, url, payload, extra_headers=None):
    """
    Calls the API via browser JS and returns:
    (status_code, response_text, duration_in_seconds)
    """
    start_time = time.time()
    status_code, response_text = call_api_with_driver(driver, url, payload, extra_headers=extra_headers)
    duration = time.time() - start_time
    return status_code, response_text, duration