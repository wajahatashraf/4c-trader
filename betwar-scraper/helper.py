# helper.py
import json
import platform
import requests
import re
import os
import undetected_chromedriver as uc
import subprocess
import unicodedata
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
import time
import warnings
from concurrent.futures import ThreadPoolExecutor, as_completed

warnings.filterwarnings("ignore", category=ResourceWarning)
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "8558614844:AAE40HrWbswm3FzxBoQ6kQPaFrv9HmGq07M")

# Get mode from environment variable (default to DEV for safety)
MODE = os.getenv("BET_MODE", "DEV").upper()
print(f"🔧 MODE: {MODE}")

# URLs and credentials based on mode
if MODE == "PROD":
    LOGIN_URL = "https://betwar.com/Logins/039/sites/betwar/index.aspx"
    MAIN_URL = "https://betwar.com/Player/main.aspx"
    USERNAME = "PIR811"
    PASSWORD = "zzpp99"
    TELEGRAM_CHAT_ID = "-4855794043"
    print("🔴 RUNNING IN PRODUCTION MODE - REAL MONEY Scraper")
else:
    LOGIN_URL = "https://betwar.com/Logins/039/sites/betwar/index.aspx"
    MAIN_URL = "https://betwar.com/Player/main.aspx"
    USERNAME = "PIR811"
    PASSWORD = "zzpp99"
    TELEGRAM_CHAT_ID = "-5256864361"
    print("🟡 RUNNING IN DEVELOPMENT MODE - TEST BETS ONLY")

# Log credentials (masked for security)
print(f"📧 Username: {USERNAME}")
print(f"🔑 Password: {'*' * len(PASSWORD)}")
print(f"🔗 Login URL: {LOGIN_URL}")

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

def get_chrome_major_version():
    system = platform.system()

    # Windows
    if system == "Windows":
        try:
            cmd = r'reg query "HKEY_CURRENT_USER\Software\Google\Chrome\BLBeacon" /v version'
            output = subprocess.check_output(cmd, shell=True, stderr=subprocess.DEVNULL)
            version = output.decode().strip().split()[-1]
            major = int(version.split(".")[0])
            print(f"Detected Chrome version: {version}")
            return major
        except Exception as e:
            raise RuntimeError("Chrome not found on Windows") from e

    # Linux (Ubuntu)
    elif system == "Linux":
        try:
            output = subprocess.check_output(
                ["google-chrome", "--version"],
                stderr=subprocess.DEVNULL
            ).decode()
            version = re.search(r"(\d+)\.", output).group(1)
            print(f"Detected Chrome version: {output.strip()}")
            return int(version)
        except Exception as e:
            raise RuntimeError("Google Chrome not found on Linux") from e

    else:
        raise RuntimeError(f"Unsupported OS: {system}")


def make_options(download_folder=None, headless=True):
    """Create Chrome options optimized for bypassing Cloudflare detection."""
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
        "profile.managed_default_content_settings.images": 2,  # disable images
    }
    opts.add_experimental_option("prefs", prefs)
    opts.set_capability("goog:loggingPrefs", {"performance": "ALL"})
    return opts


def kill_zombie_chromes():
    """Force-kill any leftover Chrome processes that weren't cleaned up by driver.quit()"""
    import subprocess
    try:
        result = subprocess.run(["pkill", "-f", "chrome"], capture_output=True)
        if result.returncode == 0:
            print("🔪 Killed leftover Chrome processes")
        time.sleep(1)
    except Exception as e:
        print(f"⚠️ pkill chrome failed: {e}")


def create_logged_in_driver(headless=True, max_retries=10):
    """Creates a Selenium driver and logs in. Returns the driver (kept open)."""
    # Force-kill any leftover Chrome zombie processes before spawning a new one
    kill_zombie_chromes()

    chrome_version = get_chrome_major_version()

    for attempt in range(1, max_retries + 1):
        driver = None
        try:
            print(f"🔄 Login attempt {attempt}/{max_retries}...")
            options = make_options(headless=headless)
            driver = uc.Chrome(options=options, version_main=chrome_version)
            wait = WebDriverWait(driver, 45)  # Increased timeout

            print("🌐 Opening login page...")
            driver.get(LOGIN_URL)

            # Give extra time for Cloudflare
            print("⏳ Waiting for Cloudflare challenge...")
            time.sleep(1)

            print("🔑 Entering credentials...")
            username_field = wait.until(EC.presence_of_element_located((By.ID, "txtAccessOfCode")))
            username_field.clear()
            username_field.send_keys(USERNAME)

            password_field = wait.until(EC.presence_of_element_located((By.ID, "txtAccessOfPassword")))
            password_field.clear()
            password_field.send_keys(PASSWORD)

            # Click login button
            login_btn = wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, "input.btn01")))
            login_btn.click()

            # Wait for redirect to any /Player/ page (could be main.aspx or notifications/Comments.aspx)
            print("⏳ Waiting for login redirect...")
            wait.until(EC.url_contains("/Player/"))

            # Handle the "Continue" interstitial alert if it appears
            try:
                continue_btn = WebDriverWait(driver, 5).until(
                    EC.element_to_be_clickable((By.ID, "cmbCancel"))
                )
                print("📢 Interstitial alert detected — clicking Continue...")
                continue_btn.click()
                WebDriverWait(driver, 15).until(EC.url_contains("/Player/main.aspx"))
                print("✅ Continue button clicked, redirected to main page.")
            except Exception:
                print("ℹ️ No interstitial alert — proceeding directly.")

            print("✅ Login successful! Browser session ready.")
            return driver

        except Exception as e:
            print(f"❌ Login attempt {attempt} failed: {str(e)[:100]}")
            if driver:
                try:
                    driver.quit()
                except:
                    pass

            if attempt < max_retries:
                wait_time = attempt * 10  # Progressive backoff: 10s, 20s, 30s
                print(f"⏳ Waiting {wait_time}s before retry...")
                time.sleep(wait_time)
            else:
                raise RuntimeError(f"Failed to login after {max_retries} attempts")


def call_api_with_driver(driver, url, payload):
    """
    Makes an API call using the Selenium driver's JavaScript execution.
    This keeps the same session/cookies as the logged-in browser.
    """
    # Convert payload to JSON string for JavaScript
    payload_json = json.dumps(payload)

    # JavaScript to make fetch request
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
            raise RuntimeError("AUTH_EXPIRED")

        if status in (401, 403):
            raise RuntimeError("AUTH_EXPIRED")

        if status == 500:
            raise RuntimeError("SERVER_500")

        if status == 0:
            raise RuntimeError("AUTH_EXPIRED")

        return status, body

    except Exception as e:
        if "AUTH_EXPIRED" in str(e) or "SERVER_500" in str(e):
            raise
        raise RuntimeError("AUTH_EXPIRED")


def timed_call_api(driver, url, payload):
    """
    Calls the API and returns:
    status_code, response_text, duration_in_seconds
    """
    start_time = time.time()
    status_code, response_text = call_api_with_driver(driver, url, payload)
    duration = time.time() - start_time
    return status_code, response_text, duration


def parse_unicode_number(val):
    """
    Correctly parses sportsbook numbers:
    +10½  -> 10.5
    -10½  -> -10.5
    166⅓  -> 166.333...
    """
    if not val:
        return ""

    val = val.strip()

    # remove o/u for totals
    if val[0] in ("o", "u"):
        val = val[1:]

    val = val.split()[0]  # remove odds

    sign = -1 if val.startswith("-") else 1
    val = val.lstrip("+-")

    whole = ""
    fraction = 0.0

    for ch in val:
        if ch.isdigit() or ch == ".":
            whole += ch
        else:
            try:
                fraction += unicodedata.numeric(ch)
            except:
                pass

    try:
        whole_val = float(whole) if whole else 0.0
        return sign * (whole_val + fraction)
    except:
        return ""


ML_LEAN = -2  # Applied to every moneyline


def add_lean(american_odds, lean=ML_LEAN):
    """
    Apply a lean to American odds, accounting for the gap between -100 and +100.
    e.g. add_lean(101, -2) → -101 (crosses the boundary, not 99)
    """
    leaned = float(american_odds) + float(lean)
    if abs(leaned) >= 100:
        return int(leaned)
    if american_odds > 0:
        return int(leaned - 200)
    return int(leaned + 200)


def build_schema(game, sport_name, limits, match_id):
    sides = game["sides"]

    # Away = lower rotation, Home = higher rotation
    v = min(sides, key=lambda x: int(x.get("rotation", 9999)))
    h = max(sides, key=lambda x: int(x.get("rotation", 0)))

    def clean_ml(val):
        try:
            val = int(val)
            return val if val != 0 else ""
        except:
            return ""

    def lean_odds(val):
        """Apply ML_LEAN to an odds value; return "" if empty/zero."""
        try:
            v = int(val)
            return add_lean(v) if v != 0 else ""
        except:
            return ""

    def get_circled(side_data, field_name):
        """Extract circled status from a field. Returns True if circled, False otherwise."""
        circled_value = side_data.get(field_name, {}).get("circled", "")
        return bool(circled_value and circled_value.strip())

    return {
        "gameDate": game.get("dateandtime", ""),
        "Sport": sport_name,
        "Match id": match_id,
        "offline": game.get("offline", False),
        # Both rotations
        "Rotation": v.get("rotation", ""),
        "HRotation": h.get("rotation", ""),

        "VTeamName": v.get("name", ""),
        "HTeamName": h.get("name", ""),

        # Spreads
        "VSpread": parse_unicode_number(v.get("spread", {}).get("line")),
        "VSpreadOdds": v.get("spread", {}).get("odds", {}).get("OddsValue", ""),
        "VSpreadCircle": get_circled(v, "spread"),

        "HSpread": parse_unicode_number(h.get("spread", {}).get("line")),
        "HSpreadOdds": h.get("spread", {}).get("odds", {}).get("OddsValue", ""),
        "HSpreadCircle": get_circled(h, "spread"),

        # Moneylines (lean applied only for NCAA)
        "VMoneyline": lean_odds(v.get("moneyline", {}).get("odds", {}).get("OddsValue", "")) if sport_name == "NCAA" else clean_ml(v.get("moneyline", {}).get("odds", {}).get("OddsValue", "")),
        "VMoneylineCircle": get_circled(v, "moneyline"),

        "HMoneyline": lean_odds(h.get("moneyline", {}).get("odds", {}).get("OddsValue", "")) if sport_name == "NCAA" else clean_ml(h.get("moneyline", {}).get("odds", {}).get("OddsValue", "")),
        "HMoneylineCircle": get_circled(h, "moneyline"),

        # Totals
        "Total": parse_unicode_number(v.get("total", {}).get("line")),
        "OverOdds": v.get("total", {}).get("odds", {}).get("OddsValue", ""),
        "OverOddsCircle": get_circled(v, "total"),

        "UnderOdds": h.get("total", {}).get("odds", {}).get("OddsValue", ""),
        "UnderOddsCircle": get_circled(h, "total"),

        "DrawMoney": "",

        "SpreadLimit": limits.get("pslimit", ""),
        "MoneyLineLimit": limits.get("mllimit", ""),
        "TotalLimit": limits.get("tolimit", "")
    }