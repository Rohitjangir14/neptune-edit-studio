import os
import requests
import json
from urllib.parse import quote_plus, urlparse

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

PIXABAY_API_KEY = os.environ.get("PIXABAY_API_KEY", "")
ALLOWED_MEDIA_DOMAINS = {"pixabay.com", "cdn.pixabay.com", "i.vimeocdn.com"}
MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024  # 100 MB limit

class PixabayClient:
    def __init__(self, api_key=None):
        self.api_key = api_key or os.environ.get("PIXABAY_API_KEY", PIXABAY_API_KEY)
        self.base_img_url = "https://pixabay.com/api/"
        self.base_vid_url = "https://pixabay.com/api/videos/"
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        }

    def is_configured(self) -> bool:
        """Returns True if a valid API key is present."""
        return bool(self.api_key and self.api_key.strip())

    def search_images(self, query, orientation="vertical", image_type="photo", per_page=10):
        if not self.is_configured():
            print("[PixabayClient] Notice: PIXABAY_API_KEY not configured. Pixabay search is disabled.")
            return []

        params = {
            "key": self.api_key,
            "q": query,
            "image_type": image_type,
            "orientation": orientation,
            "per_page": per_page,
            "safesearch": "true"
        }
        try:
            resp = requests.get(self.base_img_url, params=params, headers=self.headers, timeout=10)
            if resp.status_code == 200:
                data = resp.json()
                results = []
                for hit in data.get("hits", []):
                    results.append({
                        "id": hit.get("id"),
                        "type": "image",
                        "preview": hit.get("previewURL") or hit.get("webformatURL"),
                        "url": hit.get("largeImageURL") or hit.get("webformatURL"),
                        "tags": hit.get("tags"),
                        "width": hit.get("imageWidth"),
                        "height": hit.get("imageHeight"),
                        "views": hit.get("views"),
                        "likes": hit.get("likes")
                    })
                return results
        except Exception as e:
            print(f"Error querying Pixabay images for '{query}': {e}")
        return []

    def search_videos(self, query, per_page=10):
        if not self.is_configured():
            print("[PixabayClient] Notice: PIXABAY_API_KEY not configured. Pixabay search is disabled.")
            return []

        params = {
            "key": self.api_key,
            "q": query,
            "per_page": per_page,
            "safesearch": "true"
        }
        try:
            resp = requests.get(self.base_vid_url, params=params, headers=self.headers, timeout=10)
            if resp.status_code == 200:
                data = resp.json()
                results = []
                for hit in data.get("hits", []):
                    videos = hit.get("videos", {})
                    # Prefer large or medium
                    chosen_vid = videos.get("large") or videos.get("medium") or videos.get("small") or {}
                    results.append({
                        "id": hit.get("id"),
                        "type": "video",
                        "preview": hit.get("picture_id") and f"https://i.vimeocdn.com/video/{hit.get('picture_id')}_295x166.jpg",
                        "url": chosen_vid.get("url"),
                        "width": chosen_vid.get("width"),
                        "height": chosen_vid.get("height"),
                        "duration": hit.get("duration"),
                        "tags": hit.get("tags"),
                        "views": hit.get("views"),
                        "likes": hit.get("likes")
                    })
                return results
        except Exception as e:
            print(f"Error querying Pixabay videos for '{query}': {e}")
        return []

    def download_media(self, url, output_filepath, allowed_dir=None):
        if not url or not isinstance(url, str):
            print("[PixabayClient] Download rejected: empty or invalid URL.")
            return False

        parsed = urlparse(url)
        if parsed.scheme.lower() != "https":
            print(f"[PixabayClient] Download rejected: only HTTPS is permitted (got {parsed.scheme}).")
            return False

        hostname = (parsed.hostname or "").lower()
        if not any(hostname == domain or hostname.endswith("." + domain) for domain in ALLOWED_MEDIA_DOMAINS):
            print(f"[PixabayClient] Download rejected: domain '{hostname}' not in allowed media domains.")
            return False

        abs_out = os.path.abspath(output_filepath)
        if allowed_dir:
            abs_allowed = os.path.abspath(allowed_dir)
            try:
                if os.path.commonpath([abs_allowed, abs_out]) != abs_allowed:
                    print(f"[PixabayClient] Download rejected: output path outside allowed directory.")
                    return False
            except ValueError:
                return False

        out_dir = os.path.dirname(abs_out)
        os.makedirs(out_dir, exist_ok=True)
        tmp_out = abs_out + f".download_{os.getpid()}.tmp"

        total_bytes = 0
        try:
            with requests.get(url, headers=self.headers, stream=True, timeout=30) as r:
                r.raise_for_status()
                with open(tmp_out, "wb") as f:
                    for chunk in r.iter_content(chunk_size=65536):
                        if chunk:
                            total_bytes += len(chunk)
                            if total_bytes > MAX_DOWNLOAD_BYTES:
                                raise ValueError(f"File exceeded maximum allowed size ({MAX_DOWNLOAD_BYTES} bytes).")
                            f.write(chunk)
                    f.flush()
            os.replace(tmp_out, abs_out)
            return True
        except Exception as e:
            print(f"Failed to download from {url}: {e}")
            if os.path.exists(tmp_out):
                try: os.remove(tmp_out)
                except Exception: pass
            return False

if __name__ == "__main__":
    client = PixabayClient()
    print("Testing Pixabay Image Search for 'romantic':")
    imgs = client.search_images("romantic", per_page=3)
    print(f"Found {len(imgs)} images.")
    print("Testing Pixabay Video Search for 'artistic':")
    vids = client.search_videos("artistic", per_page=3)
    print(f"Found {len(vids)} videos.")
