# InfluFind

Describe a marketing goal in plain English → get your candidate Instagram creators
ranked by fit, using **real data** from the official Instagram Graph API.

## How it works

```
Your goal (text)  ─▶  parse into criteria (niche, audience, size, engagement…)
Candidate @handles ─▶ Instagram Graph API (Business Discovery) ─▶ real stats
                                                   │
                                                   ▼
                                    score & rank against your goal
                                                   │
                                                   ▼
                                    ranked creator cards + "why matched"
```

### The honest limits of the official Instagram API
- **Business Discovery works**: given a *public Business/Creator* `@username`, it returns
  real follower count, post count, and recent posts (likes/comments) → live engagement.
- **It cannot search by topic**, and **Hashtag Search hides usernames**. So you must
  supply candidate `@handles` (from research, competitors' follows, hashtag browsing,
  an agency list, etc.). True zero-input discovery needs a paid provider (Modash, etc.).
- **Creator location & audience demographics are not available** to third parties, so
  region filtering is skipped for live results.

---

## Run it

```bash
# from the influencer-finder folder
python server.py
# open http://localhost:5510
```

With no token it runs in **DEMO mode** (mock data) so you can click around immediately.

---

## Go live — Step 1 (easy): web-search discovery → real @handles by topic

The fastest path to real data; free, no credit card. We use **Serper.dev**, which
returns real Google results as JSON (**2,500 free searches**). Google closed its own
Custom Search JSON API to new users in 2025, so this is the easiest free replacement.

1. Go to <https://serper.dev> and **sign up** (Google login works; no card needed).
2. Open the **API Key** page in the dashboard and **copy your key**.
3. Put it in `.env`:
   ```
   SERPER_API_KEY=your_key_here
   ```
4. Restart `python server.py`.
5. Type a goal, leave the handles box **empty** → you get real Instagram profiles
   discovered by topic. Follower counts are **approximate** (read from the search
   result snippets) until you add Instagram in Step 2.

## Go live — Step 2 (optional): Instagram Graph API for exact stats

Turns the approximate Google numbers into exact, live followers + engagement.
This is the one-time setup only you can do (it needs your accounts).

1. **Make your Instagram a Business or Creator account**
   IG app → Settings → *Account type and tools* → Switch to Professional.
2. **Create a Facebook Page** and link your Instagram account to it
   (IG app → Settings → *Linked accounts*, or via the Page's settings).
3. **Create a Meta app** at <https://developers.facebook.com/apps> → *Create App* →
   type **Business**.
4. Add the **Instagram Graph API** (and **Facebook Login**) products to the app.
5. Open the **Graph API Explorer** (Tools menu), select your app, and generate a
   **User Token** with these permissions:
   `instagram_basic`, `instagram_manage_insights`, `pages_show_list`,
   `pages_read_engagement`, `business_management`.
6. **Find your Instagram Business Account ID** (this is `IG_USER_ID`):
   - `GET /me/accounts` → copy your Page's `id`
   - `GET /{page-id}?fields=instagram_business_account` → copy the `id` it returns.
7. **Exchange for a long-lived token** (~60 days) so it doesn't expire in an hour:
   `GET /oauth/access_token?grant_type=fb_exchange_token&client_id={app-id}&client_secret={app-secret}&fb_exchange_token={short-token}`
8. To pull data for accounts you don't own, submit the app for **App Review**
   (in Development mode you can test with your own + added test accounts first).

Then:

```bash
cp .env.example .env      # Windows: copy .env.example .env
# edit .env and paste your IG_ACCESS_TOKEN and IG_USER_ID
python server.py          # now serves LIVE Instagram data
```

Paste candidate `@handles` (one per line) in the UI and search.

---

## Upgrade: smarter goal parsing with Claude
`parse_goal()` in `server.py` is a keyword parser today. Swap it for a Claude API
call that returns the same dictionary for true natural-language understanding
(e.g. "credible, honest voices for young Indians considering an MBA"). Set
`ANTHROPIC_API_KEY` in `.env` when we build this step.

## Files
| File | What it is |
|------|------------|
| `server.py` | Backend: static server + `/api/search` + Instagram Graph API client + ranking |
| `index.html` | Front-end UI (talks to `/api/search`, falls back to demo data offline) |
| `.env.example` | Template for your secrets (copy to `.env`) |
