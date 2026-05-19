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
        # Let undetected_chromedriver auto-detect on macOS (used for local dev).
        chrome_app = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        try:
            output = subprocess.check_output(
                [chrome_app, "--version"], stderr=subprocess.DEVNULL
            ).decode()
            version = re.search(r"(\d+)\.", output).group(1)
            print(f"Detected Chrome version: {output.strip()}")
            return int(version)
        except Exception:
            print("⚠️ Could not detect Chrome version on macOS — letting uc auto-detect")
            return None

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
#  LOGIN — driver stays alive forever
# ═══════════════════════════════════════════════════════════════

_cached_chrome_version = None


def create_driver(headless=True, max_retries=10):
    """
    Creates a Chrome driver, logs in, and returns the LIVE driver.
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
            wait = WebDriverWait(driver, 15)

            print("🌐 Opening login page...")
            driver.get(LOGIN_URL)

            print("⏳ Waiting for Cloudflare challenge...")
            time.sleep(0.5)

            print("🔑 Entering credentials...")
            username_field = wait.until(EC.presence_of_element_located((By.ID, "txtAccessOfCode")))
            username_field.clear()
            username_field.send_keys(USERNAME)

            password_field = wait.until(EC.presence_of_element_located((By.ID, "txtAccessOfPassword")))
            password_field.clear()
            password_field.send_keys(PASSWORD)

            login_btn = wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, "input.btn01")))
            login_btn.click()

            print("⏳ Waiting for login redirect...")
            wait.until(EC.url_contains("/Player/"))

            # Handle the "Continue" interstitial alert if it appears
            try:
                continue_btn = WebDriverWait(driver, 3).until(
                    EC.element_to_be_clickable((By.ID, "cmbCancel"))
                )
                print("📢 Interstitial alert detected — clicking Continue...")
                continue_btn.click()
                WebDriverWait(driver, 10).until(EC.url_contains("/Player/main.aspx"))
            except Exception:
                pass  # No interstitial — proceed directly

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

def call_api_with_driver(driver, url, payload):
    """
    Makes an API call using the Selenium driver's JavaScript execution.
    This keeps the same session/cookies as the logged-in browser — no
    cookie extraction or requests.Session involved.

    Before executing, ensures the driver is on the correct origin page
    so that fetch() is same-origin and never blocked by the browser.
    """
    try:
        current_url = driver.current_url
        if MAIN_URL not in current_url and "betwar.com/Player" not in current_url:
            print(f"⚠️ Driver on wrong page ({current_url[:60]}) — navigating to MAIN_URL")
            driver.get(MAIN_URL)
            time.sleep(1)
    except Exception as nav_err:
        raise RuntimeError(f"AUTH_EXPIRED: driver navigation failed - {str(nav_err)[:80]}")

    payload_json = json.dumps(payload)

    script = f"""
    return await (async () => {{
        try {{
            const response = await fetch("{url}", {{
                method: "POST",
                headers: {{
                    "accept": "application/json, text/javascript, */*; q=0.01",
                    "content-type": "application/json; charset=UTF-8",
                    "x-requested-with": "XMLHttpRequest"
                }},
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
            print(f"🔒 AUTH_EXPIRED ({status}) from {url}\n   body[:500]: {str(body)[:500]}")
            raise RuntimeError("AUTH_EXPIRED")

        if status == 500:
            print(f"💥 SERVER_500 from {url}\n   body[:500]: {str(body)[:500]}")
            raise RuntimeError("SERVER_500")

        if status == 0:
            print(f"🔒 AUTH_EXPIRED (status=0) from {url} — fetch returned no response")
            raise RuntimeError("AUTH_EXPIRED")

        # HTTP 400 from Betwar's edge/WAF — body looks like
        # {"status":"error","refId":"...","message":"Bad Request"}.
        # Raise a distinct error so the caller can differentiate from a
        # server-side NPE (SERVER_500) and respond more conservatively
        # (we don't want to look bot-like by hammering relogins).
        if status == 400:
            print(f"🚫 BAD_REQUEST (400) from {url}\n   body[:500]: {str(body)[:500]}")
            raise RuntimeError(f"BAD_REQUEST: {str(body)[:200]}")

        # Any other 4xx/5xx we didn't specifically handle — raise a
        # generic HTTP_<status> error so it gets counted as a failure by
        # the scraper safety net (no more silent KeyError downstream
        # when the response body doesn't have a "d" field).
        if status >= 400:
            print(f"⚠️ HTTP {status} from {url}\n   body[:500]: {str(body)[:500]}")
            raise RuntimeError(f"HTTP_{status}: {str(body)[:200]}")

        return status, body

    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError(f"AUTH_EXPIRED: driver error - {str(e)[:100]}")


def timed_call_api(driver, url, payload):
    """
    Calls the API via browser JS and returns:
    (status_code, response_text, duration_in_seconds)
    """
    start_time = time.time()
    status_code, response_text = call_api_with_driver(driver, url, payload)
    duration = time.time() - start_time
    return status_code, response_text, duration