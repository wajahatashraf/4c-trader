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

    elif system == "Darwin":
        # macOS is local-dev only; the VM runs Linux.
        chrome_app = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        try:
            output = subprocess.check_output(
                [chrome_app, "--version"], stderr=subprocess.DEVNULL
            ).decode()
            version = re.search(r"(\d+)\.", output).group(1)
            print(f"Detected Chrome version: {output.strip()}")
            _cached_chrome_version = int(version)
            return _cached_chrome_version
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
#  LOGIN — driver stays alive forever
# ═══════════════════════════════════════════════════════════════

def create_driver(headless=True, max_retries=10):
    """
    Create Chrome driver, log into Betwar, extract JWT.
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

            print("🌐 Opening Betwar...")
            driver.get(LOGIN_URL)
            print("[*] Website opened")

            login_button = wait.until(
                EC.presence_of_element_located(
                    (By.CSS_SELECTOR, "a[data-menu='menu-login']")
                )
            )
            driver.execute_script("arguments[0].click();", login_button)
            print("[*] Login menu opened")
            time.sleep(1)

            username_input = wait.until(
                EC.visibility_of_element_located((By.ID, "customerid"))
            )
            username_input.clear()
            username_input.send_keys(USERNAME)
            print("[*] Username entered")

            password_input = driver.find_element(By.ID, "password")
            password_input.clear()
            password_input.send_keys(PASSWORD)
            print("[*] Password entered")

            # Betwar's skin names the login submit "loginSubmit" (ParadiseWager
            # uses "submit2") — accept either so a skin tweak doesn't brick login.
            submit_btn = driver.execute_script(
                "return document.querySelector('#loginSubmit') "
                "|| document.querySelector('#submit2');"
            )
            if submit_btn is None:
                raise RuntimeError("Login submit button not found (#loginSubmit/#submit2)")
            driver.execute_script("arguments[0].click();", submit_btn)
            print("[*] Login submitted")
            time.sleep(2)

            print("[*] Extracting JWT token from network logs...")
            token = extract_jwt_from_network_logs(driver)

            if not token:
                raise RuntimeError("JWT Token not found after login!")

            print(f"✅ Login successful! Token: {token[:50]}...")
            print("✅ Driver kept alive for all future API calls. (Betwar)")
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
        if "betwar.ag" not in current_url:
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
            raise RuntimeError("SERVER_500")
        if status == 0:
            raise RuntimeError("AUTH_EXPIRED")

        return status, body

    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError(f"AUTH_EXPIRED: driver error - {str(e)[:100]}")


def timed_call_api(driver, token, url, payload):
    """Call API and return (status_code, response_text, duration_seconds)."""
    start = time.time()
    status, text = call_api_with_driver(driver, token, url, payload)
    return status, text, time.time() - start


def call_api_get_with_driver(driver, token, url):
    """Make a GET API call via the browser's JS fetch()."""
    try:
        current_url = driver.current_url
        if "betwar.ag" not in current_url:
            print(f"⚠️ Driver on wrong page ({current_url[:60]}) — navigating to MAIN_URL")
            driver.get(MAIN_URL)
            time.sleep(1)
    except Exception as nav_err:
        raise RuntimeError(f"AUTH_EXPIRED: driver navigation failed - {str(nav_err)[:80]}")

    script = """
        const token = arguments[0];

        return fetch("%s", {
            method: "GET",
            credentials: "include",
            headers: {
                "Accept": "application/json, text/plain, */*",
                "Authorization": "Bearer " + token
            }
        })
        .then(res => {
            const status = res.status;
            return res.text().then(text => JSON.stringify({status: status, body: text}));
        })
        .catch(err => JSON.stringify({status: 0, error: err.toString()}));
    """ % url

    try:
        result_json = driver.execute_script(script, token)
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


def timed_call_api_get(driver, token, url):
    """GET API call returning (status_code, response_text, duration_seconds)."""
    start = time.time()
    status, text = call_api_get_with_driver(driver, token, url)
    return status, text, time.time() - start