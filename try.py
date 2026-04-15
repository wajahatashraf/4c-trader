import requests
from bs4 import BeautifulSoup
import csv

URL = "https://usparcelmaps.com/kansas_parcels.html"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Connection": "keep-alive"
}


def scrape_county_links():
    response = requests.get(URL, headers=HEADERS)
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")

    container = soup.find("div", id="sub-container-ox")
    if not container:
        raise SystemExit("Container not found!")

    data = []

    linkboxes = container.find_all("div", class_="linkbox-o")

    for box in linkboxes:
        for link in box.find_all("a"):
            name = link.get_text(strip=True)
            href = link.get("href")

            if name and href:
                data.append({
                    "county": name,
                    "url": href
                })

    return data


def save_to_csv(data, filename="kansas_parcels.csv"):
    with open(filename, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["county", "url"])
        writer.writeheader()
        writer.writerows(data)


if __name__ == "__main__":
    results = scrape_county_links()
    save_to_csv(results)

    print(f"Saved {len(results)} records to CSV.")