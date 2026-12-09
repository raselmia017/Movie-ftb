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
ID_MAP_FILE = "movie_ids.json"  # permanent map: video link -> app id (used for deep links)
# App ids are sequential numbers starting at 300001. They never start with "1"
# (custom list) or "2" (movie_capture playlist), so ids never clash across playlists.
APP_ID_START = 300001
RESERVED_ID_PREFIXES = ("1", "2")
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

def parse_date(value):
    try:
        return datetime.strptime((value or "").strip(), "%d-%b-%Y %I:%M:%S%p")
    except ValueError:
        return datetime.min

def movie_key(movie):
    # The video link (without the Referer part) identifies a movie
    return movie["link"].split("|", 1)[0]

def assign_app_ids(movies):
    """Gives every movie a permanent sequential app id. The map is never shrunk,
    so a movie keeps its id forever. New movies get the next numbers, oldest first."""
    ids = {}
    next_id = APP_ID_START
    if os.path.exists(ID_MAP_FILE):
        with open(ID_MAP_FILE, "r", encoding="utf-8") as f:
            data = json.load(f) or {}
        ids = {str(k): str(v) for k, v in (data.get("ids") or {}).items()}
        next_id = int(data.get("next_id") or APP_ID_START)
    if ids:
        next_id = max(next_id, max(int(v) for v in ids.values()) + 1)
    new_movies = [m for m in movies if movie_key(m) not in ids]
    new_movies.sort(key=lambda m: (parse_date(m.get("date")), movie_key(m)))
    for m in new_movies:
        nid = str(next_id)
        if nid.startswith(RESERVED_ID_PREFIXES):
            raise RuntimeError(f"App id {nid} starts with a reserved prefix")
        ids[movie_key(m)] = nid
        next_id += 1
    for i, m in enumerate(movies):
        movies[i] = {"id": ids[movie_key(m)], **m}
    with open(ID_MAP_FILE, "w", encoding="utf-8") as f:
        json.dump({"next_id": next_id, "ids": ids}, f, ensure_ascii=False, indent=0, sort_keys=True)
    print(f"App ids: {len(new_movies)} new, {len(ids)} total, next id {next_id}")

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
    assign_app_ids(all_movies)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(all_movies, f, ensure_ascii=False, indent=2)
    print(f"Total {len(all_movies)} movies saved to {OUTPUT_FILE}")

if __name__ == "__main__":
    main()
