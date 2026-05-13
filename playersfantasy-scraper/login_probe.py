"""
Local login probe — mirrors create_pf_driver() but with verbose diagnostics.

Usage:
    source .venv/bin/activate
    python login_probe.py            # visible browser, single attempt
    HEADLESS=1 python login_probe.py # headless (matches prod)

On any failure it dumps:
    - last URL
    - title
    - first 2000 chars of page source -> probe_page.html
    - screenshot -> probe_screen.png
"""

from __future__ import annotations

import os
import sys
import time
import traceback
from datetime import datetime

import undetected_chromedriver as uc
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait


PF_BASE_URL = "https://engine.playersfantasy.ag"
PF_LOGIN_URL = f"{PF_BASE_URL}/"
PF_USERNAME = "Gx810"
PF_PASSWORD = "aweedz"

HEADLESS = os.getenv("HEADLESS", "0") == "1"
CF_WAIT = int(os.getenv("CF_WAIT", "20"))


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S.%f')[:-3]}] {msg}", flush=True)


def make_options() -> uc.ChromeOptions:
    opts = uc.ChromeOptions()
    ua = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/148.0.0.0 Safari/537.36"
    )
    opts.add_argument(f"--user-agent={ua}")
    opts.add_argument("--lang=en-US,en")
    opts.add_argument("--start-maximized")
    opts.add_argument("--disable-blink-features=AutomationControlled")
    opts.add_argument("--disable-infobars")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    if HEADLESS:
        opts.add_argument("--headless=new")
    return opts


def dump_failure(driver, tag: str, err: Exception | None = None) -> None:
    try:
        url = driver.current_url
    except Exception:
        url = "<unavailable>"
    try:
        title = driver.title
    except Exception:
        title = "<unavailable>"
    log(f"--- FAILURE: {tag} ---")
    log(f"URL:   {url}")
    log(f"TITLE: {title}")
    if err is not None:
        log(f"ERR:   {type(err).__name__}: {str(err)[:200]}")

    try:
        src = driver.page_source or ""
        with open("probe_page.html", "w", encoding="utf-8") as f:
            f.write(src)
        log(f"PAGE_SOURCE: {len(src)} chars -> probe_page.html")
        snippet = src[:1500].replace("\n", " ")
        log(f"FIRST 1500 CHARS: {snippet}")
    except Exception as e:
        log(f"page_source unavailable: {e}")

    try:
        driver.save_screenshot("probe_screen.png")
        log("SCREENSHOT: probe_screen.png")
    except Exception as e:
        log(f"screenshot unavailable: {e}")


def main() -> int:
    log(f"HEADLESS={HEADLESS}  CF_WAIT={CF_WAIT}s  URL={PF_LOGIN_URL}")
    log("Launching Chrome...")
    driver = uc.Chrome(options=make_options())
    wait = WebDriverWait(driver, 60)

    try:
        log(f"Navigating to {PF_LOGIN_URL}")
        t0 = time.time()
        driver.get(PF_LOGIN_URL)
        log(f"driver.get() returned in {time.time()-t0:.2f}s")
        log(f"URL after get:   {driver.current_url}")
        log(f"TITLE after get: {driver.title}")

        log(f"Sleeping {CF_WAIT}s for any Cloudflare challenge...")
        time.sleep(CF_WAIT)
        log(f"URL after wait:   {driver.current_url}")
        log(f"TITLE after wait: {driver.title}")

        src_now = driver.page_source or ""
        has_user_input = 'ctl00_MainContent_ctlLogin__UserName' in src_now
        has_cf_marker = (
            "challenges.cloudflare.com" in src_now
            or "Just a moment" in src_now
            or "cf-chl" in src_now
        )
        log(f"username field present in HTML: {has_user_input}")
        log(f"Cloudflare interstitial markers: {has_cf_marker}")
        log(f"page source length: {len(src_now)}")

        log("Waiting (up to 60s) for username field...")
        try:
            username_field = wait.until(
                EC.presence_of_element_located(
                    (By.ID, "ctl00_MainContent_ctlLogin__UserName")
                )
            )
        except Exception as e:
            dump_failure(driver, "username_field_not_found", e)
            return 1
        log("Username field found.")

        username_field.clear()
        username_field.send_keys(PF_USERNAME)
        log("Typed username.")

        password_field = wait.until(
            EC.presence_of_element_located(
                (By.ID, "ctl00_MainContent_ctlLogin__Password")
            )
        )
        password_field.clear()
        password_field.send_keys(PF_PASSWORD)
        log("Typed password.")

        login_btn = wait.until(
            EC.element_to_be_clickable(
                (By.ID, "ctl00_MainContent_ctlLogin_BtnSubmit")
            )
        )
        login_btn.click()
        log("Clicked submit.")

        time.sleep(3)
        log(f"URL after submit:   {driver.current_url}")
        log(f"TITLE after submit: {driver.title}")

        post = driver.page_source or ""
        if "lnkLogout" in post or "LogOut.aspx" in post:
            log("✅ LOGIN SUCCESS — found logout link.")
            return 0
        if "ctlLogin" in post:
            dump_failure(driver, "still_on_login_page")
            return 2
        log("Login submitted; no logout marker but no login form either.")
        log("Treating as success.")
        return 0

    except Exception as e:
        log(f"UNHANDLED: {type(e).__name__}: {e}")
        traceback.print_exc()
        try:
            dump_failure(driver, "unhandled_exception", e)
        except Exception:
            pass
        return 1
    finally:
        if HEADLESS:
            try:
                driver.quit()
            except Exception:
                pass
        else:
            log("Browser kept open for inspection. Press Enter to quit...")
            try:
                input()
            except EOFError:
                pass
            try:
                driver.quit()
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())
