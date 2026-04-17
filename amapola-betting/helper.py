# helper.py
import json
import requests
import platform
import re
import subprocess
import os
import sys
import undetected_chromedriver as uc
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
import time
import warnings

warnings.filterwarnings("ignore", category=ResourceWarning)

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "8558614844:AAE40HrWbswm3FzxBoQ6kQPaFrv9HmGq07M")
FAILED_BET_CHAT_ID = "-5058177587"  # Dedicated chat for failed bets > $500

# Get mode from environment variable (default to DEV for safety)
MODE = os.getenv("BET_MODE", "DEV").upper()
print(MODE)

if MODE == "PROD":
    LOGIN_URL = "https://betamapola.com/index.php"
    MAIN_URL = "https://betamapola.com/"
    USERNAME = "pc5761"
    PASSWORD = "cas"
    TELEGRAM_CHAT_ID = "-4821594350"
    print("🔴 RUNNING IN PRODUCTION MODE - REAL MONEY BETS (BetAmapola)")
else:
    LOGIN_URL = "https://betamapola.com/index.php"
    MAIN_URL = "https://betamapola.com/"
    USERNAME = "PC8345"
    PASSWORD = "casterstst"
    TELEGRAM_CHAT_ID = "-5256864361"
    print("🟡 RUNNING IN DEVELOPMENT MODE - TEST BETS ONLY (BetAmapola)")

# ================== CHROME VERSION ==================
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
            output = subprocess.check_output(["google-chrome", "--version"], stderr=subprocess.DEVNULL).decode()
            version = re.search(r"(\d+)\.", output).group(1)
            print(f"Detected Chrome version: {output.strip()}")
            return int(version)
        except Exception:
            raise RuntimeError("Google Chrome not found on Linux")
    else:
        raise RuntimeError(f"Unsupported OS: {system}")

# ================== TELEGRAM NOTIFICATIONS ==================
def send_telegram_message(message):
    """Send a message to Telegram chat"""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("⚠️ Telegram credentials not configured")
        return False

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "parse_mode": "HTML"
    }

    try:
        response = requests.post(url, json=payload, timeout=5)
        if response.status_code == 200:
            print("✅ Telegram notification sent")
            return True
        else:
            print(f"⚠️ Telegram API error: {response.status_code} - {response.text}")
            return False
    except Exception as e:
        print(f"⚠️ Failed to send Telegram message: {e}")
        return False


def send_failed_bet_message(message):
    """Send a failed bet notification to the dedicated failed bets chat"""
    if not TELEGRAM_BOT_TOKEN or not FAILED_BET_CHAT_ID:
        print("⚠️ Failed bet Telegram credentials not configured")
        return False

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": FAILED_BET_CHAT_ID,
        "text": message,
        "parse_mode": "HTML"
    }

    try:
        response = requests.post(url, json=payload, timeout=5)
        if response.status_code == 200:
            print("✅ Failed bet notification sent to dedicated chat")
            return True
        else:
            print(f"⚠️ Telegram API error (failed bet chat): {response.status_code} - {response.text}")
            return False
    except Exception as e:
        print(f"⚠️ Failed to send failed bet Telegram message: {e}")
        return False


# ================== JWT TOKEN EXTRACTION ==================
def extract_jwt_from_network_logs(driver):
    """
    Extract JWT token from Chrome performance/network logs.
    Exact same logic as the working try.py.
    """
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
                if "login" in url.lower() or "auth" in url.lower() or "token" in url.lower():
                    request_id = log_msg["params"]["requestId"]
                    try:
                        body = driver.execute_cdp_cmd("Network.getResponseBody", {"requestId": request_id})
                        body_text = body.get("body", "")
                        if "eyJ" in body_text:
                            try:
                                body_json = json.loads(body_text)
                                for key in ["token", "Token", "access_token", "accessToken", "jwt", "id_token"]:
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

    # Fallback: check cookies
    if not token:
        cookies = driver.get_cookies()
        for cookie in cookies:
            if "eyJ" in str(cookie.get("value", "")):
                token = cookie["value"]
                break

    return token

# ================== CHROME OPTIONS ==================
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

# ================== LOGIN — driver stays alive forever ==================
def create_driver(headless=True, max_retries=10):
    """
    Creates a Chrome driver, logs into ParadiseWager, extracts the JWT token,
    and returns (driver, token).

    Uses EXACTLY the same Chrome options as the working try.py.
    """
    chrome_version = get_chrome_major_version()
    for attempt in range(1, max_retries + 1):
        driver = None
        try:
            print(f"🔄 Login attempt {attempt}/{max_retries}...")
            options = make_options(headless=headless)
            driver = uc.Chrome(options=options, version_main=chrome_version)
            wait = WebDriverWait(driver, 45)

            # 1. Open website
            print("🌐 Opening BetAmapola...")
            driver.get(LOGIN_URL)
            print("[*] Website opened")
            time.sleep(2)

            # 2. Enter credentials directly on the login page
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

            # 4. Wait for login to finish
            time.sleep(2)

            # 5. Extract JWT token
            print("[*] Extracting JWT token from network logs...")
            token = extract_jwt_from_network_logs(driver)

            if not token:
                raise RuntimeError("JWT Token not found after login!")

            print(f"✅ Login successful! Token: {token[:50]}...")
            print("✅ Driver kept alive for all future API calls. (BetAmapola)")
            return driver, token

        except Exception as e:
            print(f"❌ Login attempt {attempt} failed: {str(e)[:100]}")

            # After 3 consecutive failures, force kill the process so Docker restarts the container
            # This MUST happen BEFORE driver.quit() — quit() on a zombie driver can hang/segfault
            # and silently kill the daemon thread without ever reaching os._exit().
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


# ================== API CALL — executed inside the live browser ==================
def call_api_with_driver(driver, token, url, payload):
    """
    Makes an API call using the Selenium driver's JavaScript execution.
    Uses Bearer token for Authorization.
    Same fetch() pattern as the working try.py.
    """
    # Ensure we're on the right origin
    try:
        current_url = driver.current_url
        if "betamapola.com" not in current_url:
            print(f"⚠️ Driver on wrong page ({current_url[:60]}) — navigating to MAIN_URL")
            driver.get(MAIN_URL)
            time.sleep(1)
    except Exception as nav_err:
        raise RuntimeError(f"AUTH_EXPIRED: driver navigation failed - {str(nav_err)[:80]}")

    payload_json = json.dumps(payload)

    # Use the exact same fetch pattern as try.py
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
    """
    Calls the API via browser JS and returns:
    (status_code, response_text, duration_in_seconds)
    """
    start_time = time.time()
    status_code, response_text = call_api_with_driver(driver, token, url, payload)
    duration = time.time() - start_time
    return status_code, response_text, duration