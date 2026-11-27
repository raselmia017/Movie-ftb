import os
import json
import urllib.parse
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from bs4 import BeautifulSoup
import pytz

BASE_SERVERS = [
    "http://103.203.93.4/",
    "http://103.203.93.6/"
]

REFERER_URL = "http://103.203.93.2/"
OUTPUT_FILE = "movies.json"
MAX_WORKERS = 10
BD_TZ = pytz.timezone("Asia/Dhaka")

VIDEO_EXTENSIONS = ('.mkv', '.mp4', '.avi', '.ts', '.mov', '.wmv', '.m4v')
IMAGE_EXTENSIONS = ('.jpg', '.jpeg', '.png', '.webp')
IGNORE_PATHS = ('$recycle.bin', 'system volume information')

def create_session():
    session = requests.Session()
    retry = Retry(total=3, backoff_factor=0.5, status_forcelist=[500, 502, 503, 504])
    adapter = HTTPAdapter(max_retries=retry)
    session.mount('http://', adapter)
    session.mount('https://', adapter)
    session.headers.update({
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
    })
    return session

session = create_session()

def fetch_directory_items(url):
    try:
        res = session.get(url, timeout=12)
        if res.status_code != 200:
            return []
        soup = BeautifulSoup(res.text, "html.parser")
        items = []
        for tr in soup.find_all("tr"):
            a = tr.find("a")
            if not a:
                continue
            href = a.get("href", "")
            if not href or href.startswith("?") or href.startswith("/"):
                continue
            clean_href = urllib.parse.unquote(href)
            if any(ign in clean_href.lower() for ign in IGNORE_PATHS):
                continue
            cols = tr.find_all("td")
            date_str = cols[2].get_text(strip=True) if len(cols) >= 3 else ""
            items.append((href, date_str))
        return items
    except Exception as e:
        print(f"[!] Error fetching {url}: {e}")
        return []

def format_date(raw_date):
    if not raw_date:
        return datetime.now(BD_TZ).strftime("%d-%b-%Y %I:%M:%S") + datetime.now(BD_TZ).strftime("%p").lower()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(raw_date, fmt)
            return dt.strftime("%d-%b-%Y %I:%M:%S") + dt.strftime("%p").lower()
        except ValueError:
            pass
    return raw_date

def process_movie_folder(folder_url, folder_name, folder_date):
    sub_items = fetch_directory_items(folder_url)
    if not sub_items:
        return None
    video_url = ""
    img_url = ""
    target_date = folder_date
    for href, f_date in sub_items:
        lower = href.lower()
        full_file_url = urllib.parse.urljoin(folder_url, href)
        if any(lower.endswith(ext) for ext in VIDEO_EXTENSIONS):
            if not video_url:
                video_url = full_file_url
                if f_date:
                    target_date = f_date
        elif any(lower.endswith(ext) for ext in IMAGE_EXTENSIONS):
            if not img_url:
                img_url = full_file_url

    if video_url:
        return {
            "title": urllib.parse.unquote(folder_name.rstrip("/")),
            "details": "",
            "img": urllib.parse.unquote(img_url),
            "link": f"{urllib.parse.unquote(video_url)}|Referer={REFERER_URL}",
            "date": format_date(target_date)
        }
    return None

def crawl_category(base_url, category_name):
    category_url = urllib.parse.urljoin(base_url, category_name)
    sub_items = fetch_directory_items(category_url)
    movie_tasks = []
    for href, date_str in sub_items:
        if href.endswith("/"):
            sub_url = urllib.parse.urljoin(category_url, href)
            deeper_items = fetch_directory_items(sub_url)
            has_subfolders = any(h.endswith("/") for h, _ in deeper_items)
            has_videos = any(any(h.lower().endswith(v) for v in VIDEO_EXTENSIONS) for h, _ in deeper_items)
            if has_videos:
                movie_tasks.append((sub_url, href, date_str))
            elif has_subfolders:
                for movie_href, m_date in deeper_items:
                    if movie_href.endswith("/"):
                        m_url = urllib.parse.urljoin(sub_url, movie_href)
                        movie_tasks.append((m_url, movie_href, m_date))
    collected_movies = []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {executor.submit(process_movie_folder, url, name, date): name for url, name, date in movie_tasks}
        for future in as_completed(futures):
            res = future.result()
            if res:
                collected_movies.append(res)
    return collected_movies

def main():
    print("=== Movie Scraping Started ===")
    all_movies = []
    seen_links = set()
    for server in BASE_SERVERS:
        categories = fetch_directory_items(server)
        for cat_href, _ in categories:
            if cat_href.endswith("/"):
                movies = crawl_category(server, cat_href)
                for m in movies:
                    if m["link"] not in seen_links:
                        seen_links.add(m["link"])
                        all_movies.append(m)
    all_movies.sort(key=lambda x: x.get("date", ""), reverse=True)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(all_movies, f, ensure_ascii=False, indent=2)
    print(f"Total {len(all_movies)} movies saved to {OUTPUT_FILE}")

if __name__ == "__main__":
    main()
