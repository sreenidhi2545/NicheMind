# NicheMind — PainRadar 🧠

India-first niche research tool. Give it a niche (`pet care`, `edtech`, `real estate`)
and it scrapes live discussion and news from across the web, extracts the pain points
people are actually complaining about, and runs an LLM over that evidence to produce a
market opportunity assessment and a concrete build recommendation.

**Every request scrapes live. There is no mock dataset and no canned fallback.**
If no source returns data, the API says so instead of inventing an answer.

---

## How it works

```mermaid
flowchart TD
    A["User enters niche<br/>(e.g. 'pet care')"] --> B["POST /research"]
    B --> C{"Cached within<br/>24 hours?"}
    C -- yes --> R["Return cached result"]
    C -- no --> D["build_niche_payload()"]

    D --> S["Scrape all sources in parallel<br/>(ThreadPoolExecutor)"]

    S --> S1["Google News India<br/>RSS · no key"]
    S --> S2["Hacker News<br/>Algolia · no key"]
    S --> S3["Stack Exchange<br/>no key"]
    S --> S4["Arctic Shift<br/>Reddit archive · no key"]
    S --> S5["Reddit<br/>OAuth · key"]
    S --> S6["YouTube<br/>Data API · key"]
    S --> S7["Firecrawl<br/>key"]

    S1 & S2 & S3 & S4 & S5 & S6 & S7 --> F["Filter · dedupe · rank"]

    F --> F1["Relevance: every niche term<br/>must appear"]
    F1 --> F2["Drop sports / celebrity noise"]
    F2 --> F3["News must carry<br/>market context"]
    F3 --> F4["Rank: pain signal first,<br/>then engagement"]

    F4 --> G{"Any posts<br/>survived?"}
    G -- no --> E404["404 no_live_data"]
    G -- yes --> H["analyze_niche()<br/>Groq llama-3.3-70b"]

    H --> I{"Analysis<br/>succeeded?"}
    I -- yes --> J["Structured JSON<br/>scores · TAM · competitors"]
    I -- no --> K["Raw evidence only<br/>analysis_available: false<br/>all scores null"]

    J --> L["Cache + return"]
    K --> L
    L --> M["React frontend"]
```

### Request lifecycle

1. **Cache check** — Supabase, 24 hour TTL. Skipped entirely if Supabase is not configured.
2. **Parallel scrape** — every configured source fires at once. A source that fails,
   times out, or has no API key is logged and skipped; it never fails the request.
3. **Filter** — this is where result quality is won or lost:
   - *Relevance*: all meaningful niche terms must be present, so `pet care` does not
     match `healthcare`.
   - *Noise*: sports and celebrity reporting is dropped. Without this, `fitness`
     returns cricket injury news, because "fitness issues" means something else there.
   - *Market context*: news items must also read like commerce coverage
     (`market`, `pricing`, `startup`, `complaint`, `crore`, …). Pain words alone are
     not enough.
   - *Ranking*: posts with pain signal first, then by engagement score.
4. **Analyse** — the surviving posts are sent to Groq with a schema and strict rules.
   The prompt uses typed placeholders (`<TAM in INR Cr>`), never example values,
   so the model cannot echo a template figure back as a real estimate.
5. **Respond** — structured JSON, cached on the way out.

---

## Data sources

| Source | API key | Notes |
|---|:---:|---|
| Google News India (RSS) | — | Primary source. 5 query angles per niche, India-localised |
| Hacker News (Algolia) | — | Strong for tech and SaaS niches |
| Stack Exchange | — | Only queried when the niche maps to a known SE site |
| Arctic Shift (Reddit archive) | — | Best effort — upstream full-text search is unreliable |
| Reddit (official API) | ✅ | Highest-value source for pain points |
| YouTube Data API v3 | ✅ | India region, ranked by pain keywords |
| Firecrawl | ✅ | Quora and Indian startup news |

Three sources work with no credentials at all, so the project runs out of the box.
Keyed sources are skipped silently and logged when their key is absent.

---

## Setup

**1. Install dependencies**

```powershell
pip install -r backend/requirements.txt
cd frontend; npm install
```

**2. Configure the backend**

Copy `backend/.env.example` to `backend/.env`. The only required value is the
Groq key ([free](https://console.groq.com/keys)):

```ini
GROQ_API_KEY=your_key_here
```

Optional, in rough order of value:

```ini
# Reddit — biggest quality win. Create a "script" app at
# https://www.reddit.com/prefs/apps
REDDIT_CLIENT_ID=
REDDIT_CLIENT_SECRET=

YOUTUBE_API_KEY=
FIRECRAWL_API_KEY=

# Result caching
SUPABASE_URL=
SUPABASE_KEY=
```

**3. Run both servers**

```powershell
# terminal 1 — API on :8000
uvicorn backend.main:app --reload --port 8000

# terminal 2 — UI on :5173
cd frontend; npm run dev
```

Open http://localhost:5173.

---

## API

### `POST /research`

```json
{ "niche": "pet care" }
```

**200 — success**

```json
{
  "analysis_available": true,
  "pain_points": [
    { "title": "...", "description": "...", "score": 8.5 }
  ],
  "opportunity": "...",
  "build_recommendation": { "title": "...", "description": "..." },
  "overall_score": 8.6,
  "scores": {
    "pain_intensity": 9.0,
    "market_size": 8.0,
    "competition_gap": 8.5
  },
  "market_data": {
    "tam_estimate": "INR 1,800 Cr",
    "target_users": "1 million pet owners in urban India",
    "maturity": "Growth stage"
  },
  "competitors": {
    "existing_solutions": "...",
    "your_advantage": "...",
    "gap_to_fill": "..."
  }
}
```

**Errors**

| Status | `error_code` | Meaning |
|---|---|---|
| 400 | `invalid_niche` | Empty niche, or longer than 50 characters |
| 404 | `no_live_data` | No source returned results — try a broader keyword |
| 503 | `groq_failure` | AI analysis unavailable |
| 504 | `timeout` | AI analysis exceeded 30s |

**Degraded response.** If scraping succeeds but the LLM does not, the API still
returns 200 with `analysis_available: false`: real scraped pain points are included,
and every judgement field — scores, TAM, competitors — is `null`. The UI shows a
banner and hides the score card. Placeholder numbers are never substituted.

### `GET /health`

```json
{ "status": "ok" }
```

---

## Project structure

```
painradar/
├── backend/
│   ├── main.py                 # FastAPI app, routing, response shaping
│   ├── agents/
│   │   ├── scraper.py          # All live sources, filtering, ranking
│   │   └── analyser.py         # Groq prompt + JSON extraction
│   ├── utils/
│   │   ├── cache.py            # Supabase cache, 24h TTL
│   │   └── quality_checker.py  # Response quality scoring
│   ├── .env.example
│   └── requirements.txt
└── frontend/
    └── src/
        ├── pages/              # ResearchTool, Landing, Pricing, History
        ├── components/
        └── api/research.js     # axios client
```

---

## Design notes

**No mock data.** Earlier versions fell back to a bundled `mock_data.json` covering
six niches whenever scraping came up empty. That made failures invisible — a broken
scraper looked identical to a working one. The fallback is gone; an empty scrape now
returns `404 no_live_data`.

**No invented numbers.** When analysis fails, the response returns nulls rather than
plausible-looking defaults. A confident wrong number is worse than a visible gap.

**Filtering matters more than source count.** Adding sources is easy; the hard part is
that a niche word alone is ambiguous. `fitness` appears constantly in cricket
reporting. The market-context requirement on news items is what makes results usable.

**Graceful degradation everywhere.** Every source is wrapped so its failure is logged
and skipped. The tool stays useful with zero optional API keys configured.

---

## Built by

Sreenidhi — B.Tech CSE
[github.com/sreenidhi2545](https://github.com/sreenidhi2545)
