import os
import json
import time
import requests
from datetime import datetime, timezone

# ── Config from environment variables ──────────────────────────────────────────
IGDB_CLIENT_ID     = os.environ["IGDB_CLIENT_ID"]
IGDB_ACCESS_TOKEN  = os.environ["IGDB_ACCESS_TOKEN"]
ANTHROPIC_API_KEY  = os.environ["ANTHROPIC_API_KEY"]
NOTION_TOKEN       = os.environ["NOTION_TOKEN"]
NOTION_DATABASE_ID = os.environ["NOTION_DATABASE_ID"]   # a226669b-07a2-4e41-8730-c4086f735099

TODAY = datetime.now(timezone.utc).strftime("%Y-%m-%d")

# ── IGDB ───────────────────────────────────────────────────────────────────────
IGDB_HEADERS = {
    "Client-ID": IGDB_CLIENT_ID,
    "Authorization": f"Bearer {IGDB_ACCESS_TOKEN}",
    "Content-Type": "text/plain",
}

PLATFORM_MAP = {
    6: "PC", 48: "PS4", 167: "PS5",
    169: "Xbox One", 170: "Xbox Series", 130: "Switch",
}

def igdb_query(endpoint, body):
    url = f"https://api.igdb.com/v4/{endpoint}"
    r = requests.post(url, headers=IGDB_HEADERS, data=body)
    r.raise_for_status()
    return r.json()

def fetch_igdb_games():
    now        = int(time.time())
    in_30_days = now + 30 * 86400
    minus_3    = now - 3 * 86400

    print("Fetching new launches from IGDB…")
    launches = igdb_query("games", f"""
        fields name,first_release_date,genres.name,platforms.id,
               involved_companies.company.name,involved_companies.developer,
               involved_companies.publisher,category,url;
        where first_release_date >= {minus_3}
          & first_release_date <= {in_30_days}
          & category = 0
          & platforms = (6,48,167,169,170,130);
        sort first_release_date asc;
        limit 40;
    """)

    print("Fetching DLCs / expansions from IGDB…")
    dlcs = igdb_query("games", f"""
        fields name,first_release_date,genres.name,platforms.id,
               involved_companies.company.name,involved_companies.developer,
               involved_companies.publisher,category,parent_game.name,url;
        where first_release_date >= {minus_3}
          & first_release_date <= {in_30_days}
          & category = (1,2,11)
          & platforms = (6,48,167,169,170,130);
        sort first_release_date asc;
        limit 20;
    """)

    combined = []
    for g in launches:
        if not g.get("first_release_date"):
            continue
        combined.append(_normalise(g, "Launch"))
    for g in dlcs:
        if not g.get("first_release_date"):
            continue
        combined.append(_normalise(g, "DLC / Expansion"))

    print(f"  → {len(combined)} titles retrieved")
    return combined

def _normalise(g, release_type):
    dev = next((c["company"]["name"] for c in g.get("involved_companies", []) if c.get("developer")), "")
    pub = next((c["company"]["name"] for c in g.get("involved_companies", []) if c.get("publisher")), dev or "Unknown")
    platforms = list({PLATFORM_MAP[p["id"]] for p in g.get("platforms", []) if p["id"] in PLATFORM_MAP})
    ts = g["first_release_date"]
    return {
        "igdb_id":     g["id"],
        "name":        g["name"],
        "release_ts":  ts,
        "release_date": datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d"),
        "type":        release_type,
        "genre":       g.get("genres", [{}])[0].get("name", "Unknown"),
        "platforms":   platforms,
        "studio":      dev,
        "publisher":   pub,
        "igdb_url":    g.get("url", ""),
    }

# ── Claude enrichment ──────────────────────────────────────────────────────────
def enrich_with_claude(games):
    print("Enriching with Claude AI…")
    prompt = f"""You are a gaming industry analyst for a Discord advertising sales team.
Below is a list of upcoming game releases. For each game, add Discord advertising intelligence.

Return ONLY a valid JSON array — no markdown, no explanation, nothing else.

For each game object add these fields (keep all existing fields unchanged):
- discordFit: "Strong" | "Moderate" | "Low"
- discordFitReason: max 6 words explaining why
- budgetTier: "Strong" (AAA/major publisher), "Possible" (mid-size), "Indie" (small/self-pub)
- contactName: realistic guessed full name of a marketing or partnerships person at this company
- contactTitle: their likely job title (e.g. "Senior Marketing Manager", "Head of Partnerships")
- contactEmail: realistic guessed work email in format firstname.lastname@companydomain.com
- discordPitch: one sentence on why this title should advertise on Discord

Games:
{json.dumps(games, indent=2)}"""

    r = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": ANTHROPIC_API_KEY,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": "claude-sonnet-4-20250514",
            "max_tokens": 8000,
            "messages": [{"role": "user", "content": prompt}],
        },
    )
    r.raise_for_status()
    raw = "".join(b["text"] for b in r.json()["content"] if b["type"] == "text")
    clean = raw.replace("```json", "").replace("```", "").strip()
    start, end = clean.index("["), clean.rindex("]")
    enriched = json.loads(clean[start:end+1])
    print(f"  → Enriched {len(enriched)} titles")
    return enriched

# ── Notion ─────────────────────────────────────────────────────────────────────
NOTION_HEADERS = {
    "Authorization": f"Bearer {NOTION_TOKEN}",
    "Content-Type": "application/json",
    "Notion-Version": "2022-06-28",
}

def clear_notion_database():
    """Delete all existing rows so we start fresh each day."""
    print("Clearing existing Notion database rows…")
    has_more, cursor = True, None
    deleted = 0
    while has_more:
        payload = {"page_size": 100}
        if cursor:
            payload["start_cursor"] = cursor
        r = requests.post(
            f"https://api.notion.com/v1/databases/{NOTION_DATABASE_ID}/query",
            headers=NOTION_HEADERS,
            json=payload,
        )
        r.raise_for_status()
        data = r.json()
        for page in data["results"]:
            requests.patch(
                f"https://api.notion.com/v1/pages/{page['id']}",
                headers=NOTION_HEADERS,
                json={"archived": True},
            )
            deleted += 1
        has_more = data.get("has_more", False)
        cursor   = data.get("next_cursor")
    print(f"  → Cleared {deleted} rows")

def write_to_notion(games):
    print(f"Writing {len(games)} titles to Notion…")
    success = 0
    for g in games:
        platforms = g.get("platforms", [])
        # Ensure platforms are valid select options
        valid_platforms = [p for p in platforms if p in ["PC","PS5","PS4","Xbox Series","Xbox One","Switch"]]

        properties = {
            "Game Title": {"title": [{"text": {"content": g.get("name", "Unknown")}}]},
            "Type": {"select": {"name": g.get("type", "Launch")}},
            "Genre": {"rich_text": [{"text": {"content": g.get("genre", "")}}]},
            "Studio": {"rich_text": [{"text": {"content": g.get("studio", "")}}]},
            "Publisher": {"rich_text": [{"text": {"content": g.get("publisher", "")}}]},
            "Contact Name": {"rich_text": [{"text": {"content": g.get("contactName", "")}}]},
            "Contact Title": {"rich_text": [{"text": {"content": g.get("contactTitle", "")}}]},
            "Discord Fit Reason": {"rich_text": [{"text": {"content": g.get("discordFitReason", "")}}]},
            "Discord Pitch": {"rich_text": [{"text": {"content": g.get("discordPitch", "")}}]},
            "Last Refreshed": {"date": {"start": TODAY}},
        }

        if valid_platforms:
            properties["Platforms"] = {"multi_select": [{"name": p} for p in valid_platforms]}
        if g.get("release_date"):
            properties["Release Date"] = {"date": {"start": g["release_date"]}}
        if g.get("contactEmail"):
            properties["Contact Email"] = {"email": g["contactEmail"]}
        if g.get("igdb_url"):
            properties["IGDB URL"] = {"url": g["igdb_url"]}
        if g.get("discordFit") in ("Strong", "Moderate", "Low"):
            properties["Discord Fit"] = {"select": {"name": g["discordFit"]}}
        if g.get("budgetTier") in ("Strong", "Possible", "Indie"):
            properties["Paid Media Budget"] = {"select": {"name": g["budgetTier"]}}

        r = requests.post(
            "https://api.notion.com/v1/pages",
            headers=NOTION_HEADERS,
            json={"parent": {"database_id": NOTION_DATABASE_ID}, "properties": properties},
        )
        if r.status_code == 200:
            success += 1
        else:
            print(f"  ✗ Failed to write '{g.get('name')}': {r.text[:200]}")
        time.sleep(0.35)  # Notion rate limit: ~3 req/s

    print(f"  → Written {success}/{len(games)} titles successfully")

# ── Main ───────────────────────────────────────────────────────────────────────
def main():
    print(f"\n{'='*50}")
    print(f"Discord Gaming Ad Intelligence — {TODAY}")
    print(f"{'='*50}\n")

    games    = fetch_igdb_games()
    enriched = enrich_with_claude(games)
    clear_notion_database()
    write_to_notion(enriched)

    print(f"\n✓ Done! {len(enriched)} titles written to Notion.")
    print(f"  View: https://www.notion.so/a226669b07a24e418730c4086f735099\n")

if __name__ == "__main__":
    main()
