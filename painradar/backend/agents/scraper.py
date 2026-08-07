import base64
import html
import logging
import os
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
from dotenv import load_dotenv

try:
	from firecrawl import FirecrawlApp
except ImportError:
	FirecrawlApp = None

# Resolve the env file relative to this package, not the working directory.
load_dotenv(dotenv_path=Path(__file__).resolve().parents[1] / ".env")
logger = logging.getLogger("nichemind")

REDDIT_TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
REDDIT_SEARCH_URL = "https://oauth.reddit.com/search"
ARCTIC_SHIFT_URL = "https://arctic-shift.photon-reddit.com/api/posts/search"
GOOGLE_NEWS_URL = "https://news.google.com/rss/search"
HN_ALGOLIA_URL = "https://hn.algolia.com/api/v1/search"
STACKEXCHANGE_URL = "https://api.stackexchange.com/2.3/search/advanced"
YOUTUBE_SEARCH_URL = "https://www.googleapis.com/youtube/v3/search"
YOUTUBE_VIDEOS_URL = "https://www.googleapis.com/youtube/v3/videos"

REQUEST_TIMEOUT_SECONDS = 12
BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) NicheMind/2.0"
API_UA = "NicheMind/2.0 (market research; +https://github.com/sreenidhi2545/NicheMind)"

GOOGLE_NEWS_MAX_ITEMS = 40
GOOGLE_NEWS_QUERY_TEMPLATES = [
	"{niche} problems India",
	"{niche} complaints India",
	"{niche} industry challenges India",
	"{niche} startup shut down India",
	"{niche} customers frustrated India",
]

REDDIT_LIMIT = 25
REDDIT_SUBREDDITS = ["india", "IndiaInvestments", "bangalore", "mumbai", "developersIndia", "IndianStreetBets"]

ARCTIC_SHIFT_LIMIT = 10
ARCTIC_SHIFT_SUBREDDITS = ["india", "bangalore", "mumbai"]

HN_HITS = 20
STACKEXCHANGE_PAGESIZE = 15
YOUTUBE_MAX_RESULTS = 10
YOUTUBE_TOP_RESULTS = 5
FIRECRAWL_TOP_RESULTS = 5
FIRECRAWL_MAX_URLS = 2
FIRECRAWL_LINE_LIMIT = 10
FIRECRAWL_TIMEOUT_SECONDS = 15
FIRECRAWL_TIMEOUT_MS = FIRECRAWL_TIMEOUT_SECONDS * 1000

MAX_POSTS_RETURNED = 60

PAIN_KEYWORDS = [
	"problem",
	"issue",
	"struggle",
	"can't",
	"cannot",
	"worst",
	"fail",
	"failed",
	"difficult",
	"expensive",
	"costly",
	"scam",
	"fraud",
	"complaint",
	"frustrat",
	"broken",
	"delay",
	"refund",
	"no solution",
	"help",
	"shut down",
	"crisis",
	"lack of",
]

YOUTUBE_NEWS_CHANNELS = ["ndtv", "times now", "india today"]

# Sports/celebrity reporting reuses words like "fitness" and "recovery" in a
# sense that has nothing to do with a consumer market. Drop those outright.
NOISE_KEYWORDS = [
	"cricket",
	"bumrah",
	"kohli",
	"odi",
	"test squad",
	"ipl",
	"world cup",
	"selectors",
	"batting",
	"bowling",
	"wicket",
	"premier league",
	"captain",
	"squad",
	"ruled out",
	"tournament",
	"footballer",
	"fifa",
	"olympic",
	"tour of",
	"vs england",
	"vs australia",
	"box office",
	"trailer",
	"actress",
	"bollywood",
	"horoscope",
]

# A niche word alone is ambiguous ("fitness" matches cricket reporting). News
# items must also read like commerce coverage before we treat them as market
# evidence.
MARKET_CONTEXT_KEYWORDS = [
	"market",
	"industry",
	"sector",
	"startup",
	"customer",
	"consumer",
	"user",
	"price",
	"pricing",
	"cost",
	"subscription",
	"brand",
	"business",
	"company",
	"revenue",
	"sales",
	"d2c",
	"funding",
	"regulation",
	"guidelines",
	"complaint",
	"scam",
	"fraud",
	"service",
	"platform",
	"demand",
	"growth",
	"crore",
	"lakh",
	"rupee",
	"inr",
	"₹",
	"gst",
	"buyers",
	"sellers",
	"franchise",
]

# Stack Exchange sites worth querying, keyed by topic hints found in the niche string.
STACKEXCHANGE_SITE_HINTS = {
	"fitness": ["fitness", "gym", "workout", "exercise", "protein", "yoga", "nutrition", "diet"],
	"money.stackexchange": ["finance", "invest", "money", "tax", "insurance", "loan", "mutual fund"],
	"stackoverflow": ["saas", "api", "developer", "software", "app", "coding", "devtool", "ai", "cloud"],
	"health": ["health", "medical", "clinic", "doctor", "therapy"],
	"travel": ["travel", "tourism", "trip", "hotel", "flight"],
	"cooking": ["food", "cooking", "restaurant", "recipe", "cloud kitchen"],
	"outdoors": ["trekking", "hiking", "camping", "adventure"],
	"pets": ["pet", "dog", "cat", "veterinary"],
}


def _normalize_niche(niche: str) -> str:
	return niche.strip().lower()


def _parse_int(value) -> int:
	try:
		return int(value)
	except (TypeError, ValueError):
		return 0


def _clean_html_text(raw_html: str) -> str:
	if not raw_html:
		return ""
	cleaned = re.sub(r"<[^>]+>", " ", raw_html)
	cleaned = html.unescape(cleaned)
	return " ".join(cleaned.split()).strip()


def _has_pain_signal(text: str) -> bool:
	lowered = (text or "").lower()
	return any(keyword in lowered for keyword in PAIN_KEYWORDS)


def _is_noise(text: str) -> bool:
	lowered = (text or "").lower()
	return any(keyword in lowered for keyword in NOISE_KEYWORDS)


def _has_market_context(text: str) -> bool:
	lowered = (text or "").lower()
	return any(keyword in lowered for keyword in MARKET_CONTEXT_KEYWORDS)


def _is_relevant(text: str, niche: str) -> bool:
	"""Keep a post only if it covers the whole niche phrase, not just one
	loose word from it, and is not sports/celebrity noise."""
	lowered = (text or "").lower()
	if _is_noise(lowered):
		return False
	terms = [term for term in re.split(r"\W+", niche) if len(term) > 2]
	if not terms:
		return niche in lowered
	# Every meaningful term must appear, so "pet care" does not match "healthcare".
	return all(term in lowered for term in terms)


def _make_post(title: str, body: str, score: int, source: str, source_api: str) -> dict:
	return {
		"title": (title or "").strip()[:200],
		"body": (body or "").strip()[:300],
		"score": _parse_int(score),
		"source": source,
		"source_api": source_api,
	}


def _get(url: str, params: dict, label: str, headers: dict | None = None) -> requests.Response:
	safe_params = dict(params)
	for secret_key in ("key", "api_key", "token", "access_token"):
		if safe_params.get(secret_key):
			safe_params[secret_key] = "***redacted***"
	logger.info("%s request params=%s", label, safe_params)
	response = requests.get(
		url,
		params=params,
		headers=headers or {"User-Agent": API_UA},
		timeout=REQUEST_TIMEOUT_SECONDS,
	)
	logger.info("%s status=%s", label, response.status_code)
	return response


# ── Google News India (keyless, primary source) ────────────────────────────


def fetch_google_news(niche: str) -> list[dict]:
	normalized = _normalize_niche(niche)
	results = []
	for template in GOOGLE_NEWS_QUERY_TEMPLATES:
		query = template.format(niche=normalized)
		try:
			response = _get(
				GOOGLE_NEWS_URL,
				{"q": query, "hl": "en-IN", "gl": "IN", "ceid": "IN:en"},
				"Google News",
				headers={"User-Agent": BROWSER_UA},
			)
			if response.status_code != 200:
				continue
			root = ET.fromstring(response.content)
			for item in root.findall(".//item"):
				title = _clean_html_text(_element_text(item, "title"))
				description = _clean_html_text(_element_text(item, "description"))
				link = _element_text(item, "link") or "https://news.google.com"
				source_name = _element_text(item, "source") or "News India"
				if not title:
					continue
				blob = f"{title} {description}"
				if not _is_relevant(blob, normalized):
					continue
				# Pain words alone are not enough: "fitness issues" is sports
				# reporting. Require commerce framing before trusting the item.
				if not _has_market_context(blob):
					continue
				score = 15 if _has_pain_signal(blob) else 8
				results.append(
					_make_post(title, description or title, score, link, f"google_news ({source_name})")
				)
		except Exception as exc:
			logger.warning("Google News query failed q='%s': %s", query, exc)
	logger.info("Google News posts: %d", len(results))
	return results[:GOOGLE_NEWS_MAX_ITEMS]


def _element_text(item, tag: str) -> str:
	element = item.find(tag)
	if element is None or element.text is None:
		return ""
	return element.text


# ── Reddit official API (OAuth app-only, needs free credentials) ────────────


def _reddit_access_token() -> str | None:
	client_id = (os.getenv("REDDIT_CLIENT_ID") or "").strip()
	client_secret = (os.getenv("REDDIT_CLIENT_SECRET") or "").strip()
	if not client_id or not client_secret or client_id == "your_key_here":
		return None

	basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
	response = requests.post(
		REDDIT_TOKEN_URL,
		data={"grant_type": "client_credentials"},
		headers={"Authorization": f"Basic {basic}", "User-Agent": API_UA},
		timeout=REQUEST_TIMEOUT_SECONDS,
	)
	if response.status_code != 200:
		logger.warning("Reddit token request failed: %s %s", response.status_code, response.text[:120])
		return None
	return response.json().get("access_token")


def fetch_reddit(niche: str) -> list[dict]:
	token = _reddit_access_token()
	if not token:
		logger.info("Reddit credentials not set; skipping Reddit source")
		return []

	normalized = _normalize_niche(niche)
	headers = {"Authorization": f"Bearer {token}", "User-Agent": API_UA}
	queries = [
		(REDDIT_SEARCH_URL, {"q": f"{normalized} india problem", "limit": REDDIT_LIMIT, "sort": "relevance", "t": "year"}),
		(REDDIT_SEARCH_URL, {"q": f"{normalized} india", "limit": REDDIT_LIMIT, "sort": "top", "t": "year"}),
	]
	for subreddit in REDDIT_SUBREDDITS:
		queries.append(
			(
				f"https://oauth.reddit.com/r/{subreddit}/search",
				{"q": normalized, "restrict_sr": 1, "limit": 10, "sort": "relevance", "t": "year"},
			)
		)

	results = []
	for url, params in queries:
		try:
			response = requests.get(url, params=params, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS)
			if response.status_code != 200:
				logger.warning("Reddit search %s returned %s", url, response.status_code)
				continue
			children = response.json().get("data", {}).get("children", [])
			for child in children:
				data = child.get("data") or {}
				title = (data.get("title") or "").strip()
				body = (data.get("selftext") or "").strip()
				if not title:
					continue
				subreddit_name = (data.get("subreddit") or "reddit").strip()
				results.append(
					_make_post(
						title,
						body or title,
						data.get("score"),
						f"https://reddit.com{data.get('permalink', '')}",
						f"reddit (r/{subreddit_name})",
					)
				)
		except Exception as exc:
			logger.warning("Reddit search failed for '%s': %s", params.get("q"), exc)
	logger.info("Reddit posts: %d", len(results))
	return results


# ── Arctic Shift (keyless Reddit archive, best effort) ─────────────────────


def fetch_arctic_shift(niche: str) -> list[dict]:
	"""Arctic Shift full-text search times out server-side, so pull recent
	subreddit posts and filter locally for niche relevance."""
	normalized = _normalize_niche(niche)
	results = []
	for subreddit in ARCTIC_SHIFT_SUBREDDITS:
		try:
			response = _get(
				ARCTIC_SHIFT_URL,
				{"subreddit": subreddit, "limit": ARCTIC_SHIFT_LIMIT},
				"Arctic Shift",
			)
			if response.status_code != 200:
				continue
			posts = response.json().get("data") or []
			for item in posts:
				title = (item.get("title") or "").strip()
				body = (item.get("selftext") or "").strip()
				if not title:
					continue
				blob = f"{title} {body}"
				if not _is_relevant(blob, normalized):
					continue
				results.append(
					_make_post(
						title,
						body or title,
						item.get("score"),
						f"https://reddit.com/r/{subreddit}",
						f"arctic_shift (r/{subreddit})",
					)
				)
		except Exception as exc:
			logger.warning("Arctic Shift failed for r/%s: %s", subreddit, exc)
	logger.info("Arctic Shift posts: %d", len(results))
	return results


# ── Hacker News (keyless) ──────────────────────────────────────────────────


def fetch_hackernews(niche: str) -> list[dict]:
	normalized = _normalize_niche(niche)
	results = []
	for query in (f"{normalized} india", normalized):
		try:
			response = _get(
				HN_ALGOLIA_URL,
				{"query": query, "tags": "story", "hitsPerPage": HN_HITS},
				"HN Algolia",
			)
			if response.status_code != 200:
				continue
			for hit in response.json().get("hits", []):
				title = (hit.get("title") or hit.get("story_title") or "").strip()
				if not title or not _is_relevant(title, normalized):
					continue
				object_id = hit.get("objectID")
				results.append(
					_make_post(
						title,
						title,
						hit.get("points"),
						f"https://news.ycombinator.com/item?id={object_id}",
						"hackernews",
					)
				)
		except Exception as exc:
			logger.warning("Hacker News fetch failed for '%s': %s", query, exc)
	logger.info("Hacker News posts: %d", len(results))
	return results


# ── Stack Exchange (keyless) ───────────────────────────────────────────────


def _stackexchange_sites(niche: str) -> list[str]:
	normalized = _normalize_niche(niche)
	sites = [site for site, hints in STACKEXCHANGE_SITE_HINTS.items() if any(h in normalized for h in hints)]
	return sites[:2]


def fetch_stackexchange(niche: str) -> list[dict]:
	normalized = _normalize_niche(niche)
	sites = _stackexchange_sites(normalized)
	if not sites:
		logger.info("No Stack Exchange site matches niche '%s'; skipping", normalized)
		return []

	results = []
	for site in sites:
		try:
			response = _get(
				STACKEXCHANGE_URL,
				{
					"order": "desc",
					"sort": "relevance",
					"q": normalized,
					"site": site,
					"pagesize": STACKEXCHANGE_PAGESIZE,
					"filter": "default",
				},
				f"StackExchange ({site})",
			)
			if response.status_code != 200:
				continue
			for item in response.json().get("items", []):
				title = _clean_html_text(item.get("title") or "")
				if not title or not _is_relevant(title, normalized):
					continue
				results.append(
					_make_post(
						title,
						title,
						item.get("score"),
						item.get("link") or f"https://{site}.stackexchange.com",
						f"stackexchange ({site})",
					)
				)
		except Exception as exc:
			logger.warning("Stack Exchange fetch failed for site='%s': %s", site, exc)
	logger.info("Stack Exchange posts: %d", len(results))
	return results


# ── YouTube (needs free API key) ───────────────────────────────────────────


def _score_youtube_video(video: dict) -> int:
	title = (video.get("title") or "").lower()
	channel = (video.get("channelTitle") or "").lower()
	score = _parse_int(video.get("viewCount")) // 1000
	if _has_pain_signal(title):
		score += 50
	if any(news_channel in channel for news_channel in YOUTUBE_NEWS_CHANNELS):
		score += 30
	return score


def fetch_youtube(niche: str) -> list[dict]:
	api_key = (os.getenv("YOUTUBE_API_KEY") or "").strip()
	if not api_key or api_key == "your_key_here":
		logger.info("YOUTUBE_API_KEY not set; skipping YouTube source")
		return []

	search_response = _get(
		YOUTUBE_SEARCH_URL,
		{
			"q": f"{_normalize_niche(niche)} problems india",
			"part": "snippet",
			"type": "video",
			"maxResults": YOUTUBE_MAX_RESULTS,
			"regionCode": "IN",
			"relevanceLanguage": "en",
			"key": api_key,
		},
		"YouTube search",
	)
	if search_response.status_code != 200:
		logger.warning("YouTube search failed: %s", search_response.text[:150])
		return []

	search_items = search_response.json().get("items", [])
	video_ids = [
		((item.get("id") or {}).get("videoId") or "").strip()
		for item in search_items
		if isinstance(item, dict)
	]
	video_ids = [video_id for video_id in video_ids if video_id]
	if not video_ids:
		return []

	statistics_by_id = {}
	videos_response = _get(
		YOUTUBE_VIDEOS_URL,
		{"id": ",".join(video_ids), "part": "statistics", "key": api_key},
		"YouTube videos",
	)
	if videos_response.status_code == 200:
		for item in videos_response.json().get("items", []):
			video_id = (item.get("id") or "").strip()
			if video_id:
				statistics_by_id[video_id] = item.get("statistics") or {}

	results = []
	for item in search_items:
		video_id = ((item.get("id") or {}).get("videoId") or "").strip()
		snippet = item.get("snippet") or {}
		if not video_id:
			continue
		stats = statistics_by_id.get(video_id, {})
		video = {
			"title": _clean_html_text(snippet.get("title") or ""),
			"channelTitle": (snippet.get("channelTitle") or "").strip(),
			"viewCount": stats.get("viewCount"),
		}
		description = _clean_html_text(snippet.get("description") or "")
		results.append(
			_make_post(
				video["title"],
				description or video["title"],
				_score_youtube_video(video),
				f"https://youtube.com/watch?v={video_id}",
				"youtube",
			)
		)

	results.sort(key=lambda item: item.get("score", 0), reverse=True)
	logger.info("YouTube posts: %d", len(results))
	return results[:YOUTUBE_TOP_RESULTS]


# ── Firecrawl (needs API key) ──────────────────────────────────────────────


def _firecrawl_result_to_dict(result) -> dict:
	if result is None:
		return {}
	if isinstance(result, dict):
		return result
	model_dump = getattr(result, "model_dump", None)
	if callable(model_dump):
		return model_dump()
	dict_method = getattr(result, "dict", None)
	if callable(dict_method):
		return dict_method()
	return {}


def _scrape_firecrawl_url(app, url: str) -> dict:
	if hasattr(app, "scrape_url"):
		return app.scrape_url(url, params={"formats": ["markdown"], "timeout": FIRECRAWL_TIMEOUT_SECONDS})
	if hasattr(app, "v1") and hasattr(app.v1, "scrape_url"):
		return app.v1.scrape_url(url, formats=["markdown"], timeout=FIRECRAWL_TIMEOUT_MS)
	if hasattr(app, "scrape"):
		return app.scrape(url, formats=["markdown"], timeout=FIRECRAWL_TIMEOUT_MS)
	raise AttributeError("Firecrawl scrape method not available")


def fetch_firecrawl(niche: str) -> list[dict]:
	api_key = (os.getenv("FIRECRAWL_API_KEY") or "").strip()
	if not api_key or api_key == "your_key_here" or FirecrawlApp is None:
		logger.info("FIRECRAWL_API_KEY not set; skipping Firecrawl source")
		return []

	app = FirecrawlApp(api_key=api_key)
	normalized = _normalize_niche(niche)
	urls = [
		f"https://www.quora.com/search?q={normalized}+problems+india",
		f"https://indianstartupnews.com/?s={normalized}",
	][:FIRECRAWL_MAX_URLS]

	results = []
	for url in urls:
		try:
			payload = _firecrawl_result_to_dict(_scrape_firecrawl_url(app, url))
			content = (payload.get("markdown") or "").strip()
			found = 0
			for line in content.splitlines():
				clean_line = " ".join(line.split()).strip()
				if not clean_line or not _has_pain_signal(clean_line):
					continue
				if not _is_relevant(clean_line, normalized):
					continue
				results.append(_make_post(clean_line[:80], clean_line, 10, url, "firecrawl"))
				found += 1
				if found >= FIRECRAWL_LINE_LIMIT:
					break
		except Exception as exc:
			logger.warning("Firecrawl scrape skipped for url='%s': %s", url, exc)
	logger.info("Firecrawl posts: %d", len(results))
	return results[:FIRECRAWL_TOP_RESULTS]


# ── Aggregation ────────────────────────────────────────────────────────────

SOURCES = (
	("google_news", fetch_google_news),
	("reddit", fetch_reddit),
	("arctic_shift", fetch_arctic_shift),
	("hackernews", fetch_hackernews),
	("stackexchange", fetch_stackexchange),
	("youtube", fetch_youtube),
	("firecrawl", fetch_firecrawl),
)


def _safe_fetch(name: str, fetcher, niche: str) -> list[dict]:
	try:
		return fetcher(niche) or []
	except Exception as exc:
		logger.warning("Source '%s' failed for niche='%s': %s", name, niche, exc)
		return []


def _dedupe(posts: list[dict]) -> list[dict]:
	seen = set()
	deduped = []
	for post in posts:
		if not isinstance(post, dict):
			continue
		key = (post.get("title", "").lower(), post.get("source"))
		if key in seen:
			continue
		seen.add(key)
		deduped.append(post)
	return deduped


def build_niche_payload(niche: str):
	"""Fetch live posts for a niche. Returns None when no live source
	produced data, so callers surface an honest error instead of filler."""
	if not niche or not niche.strip():
		return None

	normalized_niche = _normalize_niche(niche)
	logger.info("Scraping live sources for niche='%s'", normalized_niche)

	collected = []
	with ThreadPoolExecutor(max_workers=len(SOURCES)) as executor:
		futures = {
			name: executor.submit(_safe_fetch, name, fetcher, niche)
			for name, fetcher in SOURCES
		}
		for name, future in futures.items():
			collected.extend(future.result())

	posts = _dedupe(collected)
	# Surface pain-signal posts first, then by engagement score.
	posts.sort(
		key=lambda post: (
			_has_pain_signal(f"{post.get('title', '')} {post.get('body', '')}"),
			post.get("score", 0),
		),
		reverse=True,
	)
	posts = posts[:MAX_POSTS_RETURNED]

	logger.info("Live posts collected for '%s': %d", normalized_niche, len(posts))
	if not posts:
		return None

	return {"niche": normalized_niche, "reddit": posts}
