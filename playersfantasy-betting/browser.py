# browser.py
# ─────────────────────────────────────────────────────────────
# Chrome driver creation, login, JS-based ASP.NET form POSTs
# Adapted from BetWar's browser.py for PlayerFantasy's
# ASP.NET WebForms architecture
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
from bs4 import BeautifulSoup
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from config import PF_LOGIN_URL, PF_SPORTS_URL, PF_USERNAME, PF_PASSWORD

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
            print(f"[PF] Detected Chrome version: {version}")
            return major
        except Exception:
            raise RuntimeError("Chrome not found on Windows")
    elif system == "Linux":
        try:
            output = subprocess.check_output(
                ["google-chrome", "--version"], stderr=subprocess.DEVNULL
            ).decode()
            version = re.search(r"(\d+)\.", output).group(1)
            print(f"[PF] Detected Chrome version: {output.strip()}")
            return int(version)
        except Exception:
            raise RuntimeError("Google Chrome not found on Linux")
    else:
        raise RuntimeError(f"Unsupported OS: {system}")


# ═══════════════════════════════════════════════════════════════
#  CHROME OPTIONS
# ═══════════════════════════════════════════════════════════════

def make_pf_options(headless=True):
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
    opts.add_argument("--disable-background-timer-throttling")
    opts.add_argument("--disable-backgrounding-occluded-windows")
    opts.add_argument("--disable-renderer-backgrounding")
    if headless:
        opts.add_argument("--headless=new")
    prefs = {
        "download.prompt_for_download": False,
        "safebrowsing.enabled": True,
        "profile.managed_default_content_settings.images": 2,
    }
    opts.add_experimental_option("prefs", prefs)
    opts.set_capability("goog:loggingPrefs", {"performance": "ALL"})
    return opts


# ═══════════════════════════════════════════════════════════════
#  ZOMBIE CLEANUP
# ═══════════════════════════════════════════════════════════════

def kill_zombie_chromes():
    try:
        result = subprocess.run(["pkill", "-f", "chrome"], capture_output=True)
        if result.returncode == 0:
            print("[PF] 🔪 Killed leftover Chrome processes")
        time.sleep(1)
    except Exception as e:
        print(f"[PF] ⚠️ pkill chrome failed: {e}")


# ═══════════════════════════════════════════════════════════════
#  LOGIN — driver stays alive forever
# ═══════════════════════════════════════════════════════════════

def create_pf_driver(headless=True, max_retries=10):
    """
    Creates a Chrome driver, logs into PlayerFantasy, returns the LIVE driver.
    The driver stays open so all subsequent page requests reuse the same
    authenticated session (cookies: ASP.NET_SessionId, cf_clearance, SERVERID).
    """
    kill_zombie_chromes()
    chrome_version = get_chrome_major_version()

    for attempt in range(1, max_retries + 1):
        driver = None
        try:
            print(f"[PF] 🔄 Login attempt {attempt}/{max_retries}...")
            options = make_pf_options(headless=headless)
            driver = uc.Chrome(options=options, version_main=chrome_version)
            wait = WebDriverWait(driver, 45)

            print("[PF] 🌐 Opening login page...")
            driver.get(PF_LOGIN_URL)

            print("[PF] ⏳ Waiting for Cloudflare challenge...")
            time.sleep(1)

            print("[PF] 🔑 Entering credentials...")
            username_field = wait.until(EC.presence_of_element_located(
                (By.ID, "ctl00_MainContent_ctlLogin__UserName")
            ))
            username_field.clear()
            username_field.send_keys(PF_USERNAME)

            password_field = wait.until(EC.presence_of_element_located(
                (By.ID, "ctl00_MainContent_ctlLogin__Password")
            ))
            password_field.clear()
            password_field.send_keys(PF_PASSWORD)

            login_btn = wait.until(EC.element_to_be_clickable(
                (By.ID, "ctl00_MainContent_ctlLogin_BtnSubmit")
            ))
            login_btn.click()

            print("[PF] ⏳ Waiting for login redirect...")
            time.sleep(0.5)

            page_source = driver.page_source
            if "lnkLogout" in page_source or "LogOut.aspx" in page_source:
                print(f"[PF] ✅ Login successful! Driver kept alive.")
                return driver
            elif "Welcome" in driver.current_url or "wager" in driver.current_url:
                print(f"[PF] ✅ Login successful (URL: {driver.current_url})")
                return driver
            else:
                if "ctlLogin" in page_source:
                    raise Exception("Still on login page — credentials may be wrong")
                print("[PF] ℹ️ Proceeding anyway...")
                return driver

        except Exception as e:
            print(f"[PF] ❌ Login attempt {attempt} failed: {str(e)[:150]}")

            if attempt >= 3:
                print("[PF] 💀 3 consecutive login failures — force killing process for Docker restart...")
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
                print(f"[PF] ⏳ Waiting {wait_time}s before retry...")
                time.sleep(wait_time)
            else:
                raise RuntimeError(f"[PF] Failed to login after {max_retries} attempts")


# ═══════════════════════════════════════════════════════════════
#  ASP.NET FORM HELPERS
# ═══════════════════════════════════════════════════════════════

def extract_aspnet_fields(html):
    """Extract __VIEWSTATE, __VIEWSTATEGENERATOR, __EVENTVALIDATION from HTML."""
    soup = BeautifulSoup(html, "html.parser")
    fields = {}
    for name in ("__VIEWSTATE", "__VIEWSTATEGENERATOR", "__EVENTVALIDATION"):
        el = soup.find("input", {"name": name})
        fields[name] = el["value"] if el else ""
    return fields


def js_post_form(driver, url, form_data):
    """
    Execute a POST request via JavaScript fetch() inside the live browser.
    This uses the browser's authenticated session (cookies) automatically.

    Args:
        driver: live Selenium driver
        url: target URL to POST to
        form_data: dict of form fields

    Returns: (status_code, response_body_html, duration_seconds)
    Raises: RuntimeError on auth/server errors
    """
    form_data_js = json.dumps(form_data)

    script = f"""
    return await (async () => {{
        try {{
            const formData = {form_data_js};
            const params = new URLSearchParams();
            for (const [key, value] of Object.entries(formData)) {{
                params.append(key, value);
            }}
            const response = await fetch("{url}", {{
                method: "POST",
                headers: {{"Content-Type": "application/x-www-form-urlencoded"}},
                body: params.toString()
            }});
            const status = response.status;
            const text = await response.text();
            return JSON.stringify({{"status": status, "body": text}});
        }} catch (error) {{
            return JSON.stringify({{"status": 0, "error": error.toString()}});
        }}
    }})();
    """

    start = time.time()
    result_json = driver.execute_script(script)
    duration = time.time() - start
    result = json.loads(result_json)

    status = result.get("status", 0)
    body = result.get("body", "")
    error = result.get("error", "")

    if error:
        raise RuntimeError(f"AUTH_EXPIRED: JS fetch error: {error}")
    if status in (401, 403):
        raise RuntimeError("AUTH_EXPIRED")
    if status == 500:
        raise RuntimeError("SERVER_500")
    if status == 0:
        raise RuntimeError("AUTH_EXPIRED")
    # Check if session expired (redirected to login)
    if "ctlLogin" in body and "BtnSubmit" in body:
        raise RuntimeError("AUTH_EXPIRED")

    return status, body, duration


def navigate_to_sports_page(driver):
    """
    Navigate the driver to CreateSports.aspx and return the page HTML.
    This is needed to get the ASP.NET ViewState for form POSTs.
    """
    print("[PF] 📡 Loading sports page...")
    driver.get(f"{PF_SPORTS_URL}?WT=0")
    # Wait for the page to be ready: either a Continue button (sports page)
    # or the login form (session expired) — whichever appears first
    try:
        WebDriverWait(driver, 10).until(
            lambda d: d.find_elements(By.CSS_SELECTOR, "input[type='submit'][value='Continue']")
                      or d.find_elements(By.ID, "ctl00_MainContent_ctlLogin_BtnSubmit")
        )
    except Exception:
        time.sleep(0.5)
    html = driver.page_source

    # Verify we're still logged in
    if "ctlLogin" in html and "BtnSubmit" in html:
        raise RuntimeError("AUTH_EXPIRED: redirected to login page")

    return html
