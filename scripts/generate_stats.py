#!/usr/bin/env python3
"""Generate Gruvbox-themed GitHub profile SVG cards (public + private repos).

Zero-dependency Python 3 standard library script that fetches metrics from
GitHub's GraphQL API (or falls back to public REST) and outputs deterministic,
GitHub-safe static SVGs:
  - stats.svg
  - top-langs.svg
  - activity-graph.svg
"""

from __future__ import annotations

import argparse
import datetime
import gzip
import html
import json
import math
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

GRAPHQL_URL = "https://api.github.com/graphql"
REST_BASE_URL = "https://api.github.com"
CONTRIB_API_URL = "https://github-contributions-api.jogruber.de/v4/{username}?y=last"

FONT_FAMILY = "'Segoe UI', Ubuntu, -apple-system, BlinkMacSystemFont, sans-serif"

# Gruvbox Dark palette matching streak-stats & github-readme-stats theme=gruvbox
GRUVBOX = {
    "bg": "#282828",
    "surface": "#3c3836",
    "grid": "#504945",
    "title": "#fabd2f",
    "label": "#8ec07c",
    "value": "#ebdbb2",
    "muted": "#d5c4a1",
    "subtle": "#a89984",
    "accent": "#fe8019",
    "line": "#fabd2f",
    "point": "#fe8019",
}

LANGUAGE_COLORS = {
    "Python": "#3572A5",
    "JavaScript": "#f1e05a",
    "TypeScript": "#3178c6",
    "HTML": "#e34c26",
    "CSS": "#563d7c",
    "PHP": "#4F5D95",
    "Blade": "#f7523f",
    "C++": "#f34b7d",
    "C": "#555555",
    "C#": "#178600",
    "Shell": "#89e051",
    "Go": "#00ADD8",
    "Rust": "#dea584",
    "Java": "#b07219",
    "Jupyter Notebook": "#DA5B0B",
    "SCSS": "#c6538c",
    "Vue": "#41b883",
    "Dockerfile": "#384d54",
    "Ruby": "#701516",
    "Kotlin": "#A97BFF",
    "Swift": "#F05138",
    "Dart": "#00B4AB",
    "SQL": "#e38c00",
    "HCL": "#844FBA",
    "YAML": "#cb171e",
    "Makefile": "#427819",
}

DEFAULT_LANG_COLOR = "#fabd2f"

LANG_ALIASES = {
    "Blade": "PHP",
}

DEFAULT_LANG_TAGS = {
    "JavaScript": "Expo / React Native",
    "TypeScript": "Expo / React Native",
    "PHP": "Laravel + Blade",
    "Kotlin": "Expo Android",
}


def _normalize_lang_name(raw_name: str) -> str:
    return LANG_ALIASES.get(raw_name, raw_name)


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------


def _http_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
    timeout: int = 45,
) -> Any:
    req_headers = {
        "User-Agent": "github-readme-stats-generator/1.0",
        "Accept": "application/json",
        "Accept-Encoding": "gzip",
    }
    if headers:
        req_headers.update(headers)
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    if data is not None:
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw_bytes = resp.read()
        if resp.headers.get("Content-Encoding", "").lower() == "gzip":
            raw_bytes = gzip.decompress(raw_bytes)
        return json.loads(raw_bytes.decode("utf-8"))


def _graphql_request(
    token: str,
    query: str,
    variables: dict[str, Any] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {"query": query}
    if variables:
        body["variables"] = variables
    resp = _http_json(
        GRAPHQL_URL,
        method="POST",
        headers={"Authorization": f"bearer {token}"},
        payload=body,
    )
    if "errors" in resp and not resp.get("data"):
        messages = "; ".join(e.get("message", str(e)) for e in resp["errors"])
        raise RuntimeError(f"GraphQL error: {messages}")
    return resp.get("data") or {}


# ---------------------------------------------------------------------------
# Tier 1 & Tier 2: GraphQL fetcher (viewer or user)
# ---------------------------------------------------------------------------


def _fetch_via_graphql(
    token: str,
    username: str,
    *,
    use_viewer: bool,
    include_collab_repos: bool,
    exclude_repos: set[str],
) -> dict[str, Any]:
    root = "viewer" if use_viewer else "user(login: $login)"
    var_decl = "" if use_viewer else "($login: String!)"
    base_vars = {} if use_viewer else {"login": username}

    profile_query = f"""
    query{var_decl} {{
      {root} {{
        login
        name
        createdAt
        followers {{ totalCount }}
      }}
    }}
    """
    profile_data = _graphql_request(token, profile_query, base_vars)
    account = profile_data.get("viewer" if use_viewer else "user")
    if not account:
        raise RuntimeError("GraphQL returned empty account data.")

    login = account.get("login") or username
    if use_viewer and login.lower() != username.lower():
        raise RuntimeError(
            f"Viewer login '{login}' does not match target username '{username}'."
        )

    display_name = (account.get("name") or login).strip()
    followers = int((account.get("followers") or {}).get("totalCount") or 0)
    created_at_str = account.get("createdAt") or ""
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    try:
        created_year = int(created_at_str[:4])
    except (ValueError, TypeError):
        created_year = now_utc.year

    # 1. Paginate repositories (public + private when using viewer + PAT)
    affiliations = (
        "[OWNER, COLLABORATOR, ORGANIZATION_MEMBER]"
        if include_collab_repos
        else "[OWNER]"
    )
    repo_var_decl = (
        "($cursor: String)" if use_viewer else "($login: String!, $cursor: String)"
    )
    repos_query = f"""
    query{repo_var_decl} {{
      {root} {{
        repositories(
          first: 100
          after: $cursor
          affiliations: {affiliations}
          ownerAffiliations: {affiliations}
          isFork: false
        ) {{
          pageInfo {{
            hasNextPage
            endCursor
          }}
          nodes {{
            name
            nameWithOwner
            owner {{ login }}
            isPrivate
            stargazerCount
            languages(first: 20, orderBy: {{field: SIZE, direction: DESC}}) {{
              edges {{
                size
                node {{
                  name
                  color
                }}
              }}
            }}
          }}
        }}
      }}
    }}
    """

    total_stars = 0
    total_repos = 0
    private_repos = 0
    lang_bytes: dict[str, int] = {}
    lang_repo_counts: dict[str, int] = {}
    lang_colors: dict[str, str] = {}
    repo_lang_bytes: dict[str, dict[str, int]] = {}

    def _record_repo_languages(repo_node: dict[str, Any], *, update_totals: bool) -> None:
        r_name = (repo_node.get("name") or "").strip()
        r_full = (repo_node.get("nameWithOwner") or r_name).strip()
        r_key = r_full.lower()
        if not r_key or r_name.lower() in exclude_repos or r_key in exclude_repos:
            return
        edges = (repo_node.get("languages") or {}).get("edges") or []
        per_repo: dict[str, int] = {}
        seen_in_repo: set[str] = set()
        for edge in edges:
            size = int(edge.get("size") or 0)
            node = edge.get("node") or {}
            raw_lname = node.get("name")
            if not raw_lname or size <= 0:
                continue
            lname = _normalize_lang_name(raw_lname)
            per_repo[lname] = per_repo.get(lname, 0) + size
            if update_totals:
                lang_bytes[lname] = lang_bytes.get(lname, 0) + size
                if lname not in seen_in_repo:
                    lang_repo_counts[lname] = lang_repo_counts.get(lname, 0) + 1
                    seen_in_repo.add(lname)
            # Only set color from canonical (non-aliased) language or fallback dict
            if raw_lname == lname and node.get("color"):
                lang_colors[lname] = node["color"]
            elif lname not in lang_colors and lname in LANGUAGE_COLORS:
                lang_colors[lname] = LANGUAGE_COLORS[lname]
        if per_repo:
            repo_lang_bytes[r_key] = per_repo

    cursor: str | None = None
    while True:
        q_vars: dict[str, Any] = dict(base_vars)
        q_vars["cursor"] = cursor
        page_data = _graphql_request(token, repos_query, q_vars)
        acct_node = page_data.get("viewer" if use_viewer else "user") or {}
        repos_conn = acct_node.get("repositories") or {}
        nodes = repos_conn.get("nodes") or []
        for repo in nodes:
            if not repo:
                continue
            owner_login = ((repo.get("owner") or {}).get("login") or "").strip()
            total_repos += 1
            if repo.get("isPrivate"):
                private_repos += 1
            if not owner_login or owner_login.lower() == login.lower():
                total_stars += int(repo.get("stargazerCount") or 0)

            _record_repo_languages(repo, update_totals=True)

        page_info = repos_conn.get("pageInfo") or {}
        if not page_info.get("hasNextPage"):
            break
        cursor = page_info.get("endCursor")
        if not cursor:
            break

    # 2. All-time contributions year-by-year (public + private) + per-repo activity
    contrib_var_decl = (
        "($from: DateTime!, $to: DateTime!)"
        if use_viewer
        else "($login: String!, $from: DateTime!, $to: DateTime!)"
    )
    contrib_query = f"""
    query{contrib_var_decl} {{
      {root} {{
        contributionsCollection(from: $from, to: $to) {{
          totalCommitContributions
          restrictedContributionsCount
          totalPullRequestContributions
          totalIssueContributions
          totalPullRequestReviewContributions
          commitContributionsByRepository(maxRepositories: 100) {{
            repository {{
              name
              nameWithOwner
              languages(first: 15, orderBy: {{field: SIZE, direction: DESC}}) {{
                edges {{
                  size
                  node {{
                    name
                    color
                  }}
                }}
              }}
            }}
            contributions(first: 100) {{
              totalCount
              nodes {{
                commitCount
              }}
            }}
          }}
          pullRequestContributionsByRepository(maxRepositories: 100) {{
            repository {{
              name
              nameWithOwner
              languages(first: 15, orderBy: {{field: SIZE, direction: DESC}}) {{
                edges {{
                  size
                  node {{
                    name
                    color
                  }}
                }}
              }}
            }}
            contributions(first: 1) {{
              totalCount
            }}
          }}
        }}
      }}
    }}
    """

    total_commits = 0
    total_prs = 0
    total_issues = 0
    total_reviews = 0
    repo_activity: dict[str, float] = {}

    for year in range(created_year, now_utc.year + 1):
        c_vars: dict[str, Any] = dict(base_vars)
        c_vars["from"] = f"{year}-01-01T00:00:00Z"
        c_vars["to"] = f"{year}-12-31T23:59:59Z"
        c_data = _graphql_request(token, contrib_query, c_vars)
        acct_node = c_data.get("viewer" if use_viewer else "user") or {}
        coll = acct_node.get("contributionsCollection") or {}
        total_commits += int(coll.get("totalCommitContributions") or 0) + int(
            coll.get("restrictedContributionsCount") or 0
        )
        total_prs += int(coll.get("totalPullRequestContributions") or 0)
        total_issues += int(coll.get("totalIssueContributions") or 0)
        total_reviews += int(coll.get("totalPullRequestReviewContributions") or 0)

        for item in coll.get("commitContributionsByRepository") or []:
            repo_node = item.get("repository")
            if not repo_node:
                continue
            r_name = (repo_node.get("name") or "").strip()
            r_key = (repo_node.get("nameWithOwner") or r_name).strip().lower()
            if not r_key or r_name.lower() in exclude_repos or r_key in exclude_repos:
                continue
            if r_key not in repo_lang_bytes:
                _record_repo_languages(repo_node, update_totals=False)
            contribs = item.get("contributions") or {}
            c_nodes = contribs.get("nodes") or []
            total_days = int(contribs.get("totalCount") or 0)
            sampled = sum(int((n or {}).get("commitCount") or 0) for n in c_nodes)
            if c_nodes and total_days > len(c_nodes):
                commits_est = sampled * (total_days / len(c_nodes))
            else:
                commits_est = float(sampled)
            if commits_est > 0:
                repo_activity[r_key] = repo_activity.get(r_key, 0.0) + commits_est

        for item in coll.get("pullRequestContributionsByRepository") or []:
            repo_node = item.get("repository")
            if not repo_node:
                continue
            r_name = (repo_node.get("name") or "").strip()
            r_key = (repo_node.get("nameWithOwner") or r_name).strip().lower()
            if not r_key or r_name.lower() in exclude_repos or r_key in exclude_repos:
                continue
            if r_key not in repo_lang_bytes:
                _record_repo_languages(repo_node, update_totals=False)
            pr_cnt = int((item.get("contributions") or {}).get("totalCount") or 0)
            if pr_cnt > 0:
                repo_activity[r_key] = repo_activity.get(r_key, 0.0) + (pr_cnt * 3.0)

    # 3. Last 31 days contribution calendar (dedicated query spans year boundaries)
    today_date = now_utc.date()
    start_date = today_date - datetime.timedelta(days=30)
    cal_query = f"""
    query{contrib_var_decl} {{
      {root} {{
        contributionsCollection(from: $from, to: $to) {{
          contributionCalendar {{
            weeks {{
              contributionDays {{
                date
                contributionCount
              }}
            }}
          }}
        }}
      }}
    }}
    """
    cal_vars: dict[str, Any] = dict(base_vars)
    cal_vars["from"] = f"{start_date.isoformat()}T00:00:00Z"
    cal_vars["to"] = f"{today_date.isoformat()}T23:59:59Z"
    cal_data = _graphql_request(token, cal_query, cal_vars)
    acct_node = cal_data.get("viewer" if use_viewer else "user") or {}
    weeks = (
        (acct_node.get("contributionsCollection") or {})
        .get("contributionCalendar", {})
        .get("weeks")
        or []
    )

    counts_by_date: dict[str, int] = {}
    for week in weeks:
        for day in week.get("contributionDays") or []:
            d_str = day.get("date")
            if d_str:
                counts_by_date[d_str] = int(day.get("contributionCount") or 0)

    days_31 = _build_31_day_series(start_date, counts_by_date)

    return {
        "username": login,
        "display_name": display_name,
        "source": "graphql-viewer" if use_viewer else "graphql-user",
        "includes_private": use_viewer,
        "total_stars": total_stars,
        "total_commits": total_commits,
        "total_prs": total_prs,
        "total_issues": total_issues,
        "total_reviews": total_reviews,
        "total_repos": total_repos,
        "private_repos": private_repos,
        "followers": followers,
        "lang_bytes": lang_bytes,
        "lang_repo_counts": lang_repo_counts,
        "lang_colors": lang_colors,
        "repo_lang_bytes": repo_lang_bytes,
        "repo_activity": repo_activity,
        "days_31": days_31,
    }


# ---------------------------------------------------------------------------
# Tier 3: Public REST fallback
# ---------------------------------------------------------------------------


def _fetch_via_public_rest(
    username: str,
    *,
    token: str | None,
    exclude_repos: set[str],
) -> dict[str, Any]:
    headers: dict[str, str] = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"bearer {token}"

    user_data = _http_json(
        f"{REST_BASE_URL}/users/{urllib.parse.quote(username)}",
        headers=headers,
    )
    login = user_data.get("login") or username
    display_name = (user_data.get("name") or login).strip()
    followers = int(user_data.get("followers") or 0)

    # Paginate owned public repos
    repos: list[dict[str, Any]] = []
    page = 1
    while True:
        url = (
            f"{REST_BASE_URL}/users/{urllib.parse.quote(username)}/repos"
            f"?per_page=100&type=owner&page={page}"
        )
        batch = _http_json(url, headers=headers)
        if not batch:
            break
        repos.extend(batch)
        if len(batch) < 100:
            break
        page += 1

    total_stars = 0
    total_repos = 0
    lang_bytes: dict[str, int] = {}
    lang_repo_counts: dict[str, int] = {}
    lang_colors: dict[str, str] = {}

    for repo in repos:
        if repo.get("fork"):
            continue
        total_repos += 1
        total_stars += int(repo.get("stargazers_count") or 0)
        repo_name = (repo.get("name") or "").strip()
        if repo_name.lower() in exclude_repos:
            continue

        lang_url = repo.get("languages_url")
        repo_langs: dict[str, int] = {}
        if lang_url:
            try:
                repo_langs = _http_json(lang_url, headers=headers, timeout=15)
            except (urllib.error.URLError, urllib.error.HTTPError, RuntimeError, TimeoutError, OSError):
                repo_langs = {}

        if not repo_langs and repo.get("language"):
            # Fallback if languages endpoint was rate-limited
            fallback_size = max(int(repo.get("size") or 1) * 1024, 1)
            repo_langs = {repo["language"]: fallback_size}

        seen_in_repo: set[str] = set()
        for raw_lname, size in repo_langs.items():
            if size <= 0:
                continue
            lname = _normalize_lang_name(raw_lname)
            lang_bytes[lname] = lang_bytes.get(lname, 0) + int(size)
            if lname not in seen_in_repo:
                lang_repo_counts[lname] = lang_repo_counts.get(lname, 0) + 1
                seen_in_repo.add(lname)
            if lname in LANGUAGE_COLORS:
                lang_colors[lname] = LANGUAGE_COLORS[lname]

    # Public commits, PRs, issues (gracefully handle 403 search rate limits)
    total_commits = 0
    try:
        commit_headers = dict(headers)
        commit_headers["Accept"] = "application/vnd.github.cloak-preview+json"
        c_res = _http_json(
            f"{REST_BASE_URL}/search/commits?q=author:{urllib.parse.quote(username)}",
            headers=commit_headers,
        )
        total_commits = int(c_res.get("total_count") or 0)
    except (urllib.error.URLError, urllib.error.HTTPError, RuntimeError):
        total_commits = 0

    total_prs = 0
    try:
        pr_res = _http_json(
            f"{REST_BASE_URL}/search/issues?q=author:{urllib.parse.quote(username)}+type:pr",
            headers=headers,
        )
        total_prs = int(pr_res.get("total_count") or 0)
    except (urllib.error.URLError, urllib.error.HTTPError, RuntimeError):
        total_prs = 0

    total_issues = 0
    try:
        iss_res = _http_json(
            f"{REST_BASE_URL}/search/issues?q=author:{urllib.parse.quote(username)}+type:issue",
            headers=headers,
        )
        total_issues = int(iss_res.get("total_count") or 0)
    except (urllib.error.URLError, urllib.error.HTTPError, RuntimeError):
        total_issues = 0

    # Last 31 days daily contributions
    today_date = datetime.datetime.now(datetime.timezone.utc).date()
    start_date = today_date - datetime.timedelta(days=30)
    counts_by_date: dict[str, int] = {}

    try:
        contrib_resp = _http_json(
            CONTRIB_API_URL.format(username=urllib.parse.quote(username)),
            timeout=15,
        )
        for entry in contrib_resp.get("contributions") or []:
            d_str = entry.get("date")
            if d_str:
                counts_by_date[d_str] = int(entry.get("count") or 0)
        if total_commits == 0:
            # Estimate from yearly contribution totals if commit search was rate-limited
            totals = contrib_resp.get("total") or {}
            if isinstance(totals, dict):
                total_commits = sum(int(v) for v in totals.values() if isinstance(v, int))
    except (urllib.error.URLError, urllib.error.HTTPError, RuntimeError, ValueError):
        # Fallback to GitHub public events
        try:
            events = _http_json(
                f"{REST_BASE_URL}/users/{urllib.parse.quote(username)}/events/public?per_page=100",
                headers=headers,
            )
            for ev in events or []:
                created = (ev.get("created_at") or "")[:10]
                if not created:
                    continue
                if ev.get("type") == "PushEvent":
                    n = len((ev.get("payload") or {}).get("commits") or []) or 1
                else:
                    n = 1
                counts_by_date[created] = counts_by_date.get(created, 0) + n
        except (urllib.error.URLError, urllib.error.HTTPError, RuntimeError):
            pass

    days_31 = _build_31_day_series(start_date, counts_by_date)

    return {
        "username": login,
        "display_name": display_name,
        "source": "public-rest",
        "includes_private": False,
        "total_stars": total_stars,
        "total_commits": total_commits,
        "total_prs": total_prs,
        "total_issues": total_issues,
        "total_reviews": 0,
        "total_repos": total_repos,
        "private_repos": 0,
        "followers": followers,
        "lang_bytes": lang_bytes,
        "lang_repo_counts": lang_repo_counts,
        "lang_colors": lang_colors,
        "repo_lang_bytes": {},
        "repo_activity": {},
        "days_31": days_31,
    }


def _build_31_day_series(
    start_date: datetime.date,
    counts_by_date: dict[str, int],
) -> list[tuple[datetime.date, int]]:
    series: list[tuple[datetime.date, int]] = []
    for offset in range(31):
        d = start_date + datetime.timedelta(days=offset)
        series.append((d, counts_by_date.get(d.isoformat(), 0)))
    return series


def fetch_github_metrics(
    username: str,
    *,
    stats_token: str | None,
    fallback_token: str | None,
    include_collab_repos: bool,
    exclude_repos: set[str],
) -> dict[str, Any]:
    # Tier 1: viewer GraphQL with STATS_TOKEN (includes private repos & commits)
    if stats_token:
        try:
            return _fetch_via_graphql(
                stats_token,
                username,
                use_viewer=True,
                include_collab_repos=include_collab_repos,
                exclude_repos=exclude_repos,
            )
        except Exception as exc:
            print(f"[warn] Tier 1 (viewer GraphQL) failed: {exc}", file=sys.stderr)

    # Tier 2: user(login) GraphQL with STATS_TOKEN or FALLBACK_TOKEN
    for label, tok in (("STATS_TOKEN", stats_token), ("FALLBACK_TOKEN", fallback_token)):
        if not tok:
            continue
        try:
            return _fetch_via_graphql(
                tok,
                username,
                use_viewer=False,
                include_collab_repos=include_collab_repos,
                exclude_repos=exclude_repos,
            )
        except Exception as exc:
            print(f"[warn] Tier 2 ({label} user GraphQL) failed: {exc}", file=sys.stderr)

    # Tier 3: Public REST fallback
    print("[info] Falling back to public REST API...", file=sys.stderr)
    return _fetch_via_public_rest(
        username,
        token=fallback_token or stats_token,
        exclude_repos=exclude_repos,
    )


def build_sample_metrics(username: str) -> dict[str, Any]:
    start = datetime.date(2026, 11, 3)
    sample_counts = [
        8, 17, 12, 8, 0, 0, 15, 7, 8, 8, 16, 0, 0, 11, 23,
        8, 19, 18, 0, 0, 15, 6, 1, 10, 13, 0, 0, 14, 21, 3, 5,
    ]
    days_31 = [
        (start + datetime.timedelta(days=i), sample_counts[i]) for i in range(31)
    ]
    return {
        "username": username,
        "display_name": "Larry Kipkurui",
        "source": "sample",
        "includes_private": True,
        "total_stars": 24,
        "total_commits": 1482,
        "total_prs": 68,
        "total_issues": 31,
        "total_reviews": 19,
        "total_repos": 42,
        "private_repos": 18,
        "followers": 29,
        "lang_bytes": {
            "Python": 820_000,
            "JavaScript": 310_000,
            "TypeScript": 145_000,
            "CSS": 95_000,
            "HTML": 62_000,
            "PHP": 41_000,
            "C++": 18_000,
        },
        "lang_repo_counts": {
            "Python": 18,
            "JavaScript": 12,
            "TypeScript": 6,
            "CSS": 10,
            "HTML": 9,
            "PHP": 3,
            "C++": 2,
        },
        "lang_colors": {k: LANGUAGE_COLORS[k] for k in LANGUAGE_COLORS},
        "repo_lang_bytes": {
            "org/laravel-api": {"PHP": 320_000, "Blade": 180_000, "HTML": 40_000, "CSS": 60_000},
            "org/expo-mobile": {"TypeScript": 420_000, "JavaScript": 60_000, "CSS": 30_000},
            "larrykipkurui/old-python-lab": {"Python": 900_000, "HTML": 80_000},
            "org/untouched-js-repo": {"JavaScript": 2_000_000},
        },
        "repo_activity": {
            "org/laravel-api": 620.0,
            "org/expo-mobile": 480.0,
            "larrykipkurui/old-python-lab": 25.0,
            "org/untouched-js-repo": 0.0,
        },
        "days_31": days_31,
    }


# ---------------------------------------------------------------------------
# Metrics math: language weighting & rank calculation
# ---------------------------------------------------------------------------


def compute_top_languages(
    lang_bytes: dict[str, int],
    lang_repo_counts: dict[str, int],
    lang_colors: dict[str, str],
    *,
    langs_count: int,
    size_weight: float,
    count_weight: float,
    hide_langs: set[str],
    repo_lang_bytes: dict[str, dict[str, int]] | None = None,
    repo_activity: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    scored: list[tuple[float, str]] = []

    # Primary: weight each repository's language shares by user's commit + PR activity
    if repo_lang_bytes and repo_activity:
        activity_scores: dict[str, float] = {}
        for repo_key, pts in repo_activity.items():
            if pts <= 0:
                continue
            raw_langs = repo_lang_bytes.get(repo_key) or {}
            normalized_repo: dict[str, int] = {}
            for raw_name, byte_val in raw_langs.items():
                if byte_val <= 0:
                    continue
                lname = _normalize_lang_name(raw_name)
                if lname.lower() in hide_langs:
                    continue
                normalized_repo[lname] = normalized_repo.get(lname, 0) + int(byte_val)
            repo_sum = sum(normalized_repo.values())
            if repo_sum <= 0:
                continue
            for lname, lbytes in normalized_repo.items():
                activity_scores[lname] = activity_scores.get(lname, 0.0) + pts * (
                    lbytes / repo_sum
                )
        if activity_scores:
            scored = [(score, name) for name, score in activity_scores.items()]

    # Fallback (e.g. public REST mode): byte-size & repo-count weighting
    if not scored:
        merged_bytes: dict[str, int] = {}
        merged_counts: dict[str, int] = {}
        for raw_name, byte_count in lang_bytes.items():
            if byte_count <= 0:
                continue
            lname = _normalize_lang_name(raw_name)
            if lname.lower() in hide_langs:
                continue
            merged_bytes[lname] = merged_bytes.get(lname, 0) + byte_count
            merged_counts[lname] = max(
                merged_counts.get(lname, 0),
                lang_repo_counts.get(raw_name, 1),
            )
        for name, byte_count in merged_bytes.items():
            repo_cnt = max(merged_counts.get(name, 1), 1)
            weight = (byte_count ** size_weight) * (repo_cnt ** count_weight)
            scored.append((weight, name))

    scored.sort(key=lambda item: (-item[0], item[1]))
    top = scored[: max(langs_count, 1)]
    total_weight = sum(w for w, _ in top)
    if total_weight <= 0:
        return []

    result: list[dict[str, Any]] = []
    for weight, name in top:
        pct = (weight / total_weight) * 100.0
        color = lang_colors.get(name) or LANGUAGE_COLORS.get(name) or DEFAULT_LANG_COLOR
        result.append(
            {
                "name": name,
                "percent": pct,
                "color": color,
            }
        )
    return result


def _exponential_cdf(x: float) -> float:
    return 1.0 - (2.0 ** (-x))


def _log_normal_cdf(x: float) -> float:
    return x / (1.0 + x)


def calculate_rank(
    *,
    commits: int,
    prs: int,
    issues: int,
    reviews: int,
    stars: int,
    followers: int,
) -> tuple[str, float]:
    """Return (rank_label, progress_0_to_100) matching github-readme-stats."""
    commits_median, commits_weight = 1000.0, 2.0
    prs_median, prs_weight = 50.0, 3.0
    issues_median, issues_weight = 25.0, 1.0
    reviews_median, reviews_weight = 2.0, 1.0
    stars_median, stars_weight = 50.0, 4.0
    followers_median, followers_weight = 10.0, 1.0

    total_weight = (
        commits_weight
        + prs_weight
        + issues_weight
        + reviews_weight
        + stars_weight
        + followers_weight
    )

    rank_score = 1.0 - (
        commits_weight * _exponential_cdf(commits / commits_median)
        + prs_weight * _exponential_cdf(prs / prs_median)
        + issues_weight * _exponential_cdf(issues / issues_median)
        + reviews_weight * _exponential_cdf(reviews / reviews_median)
        + stars_weight * _log_normal_cdf(stars / stars_median)
        + followers_weight * _log_normal_cdf(followers / followers_median)
    ) / total_weight

    percentile = max(0.0, min(100.0, rank_score * 100.0))

    thresholds = [
        (1.0, "S"),
        (12.5, "A+"),
        (25.0, "A"),
        (37.5, "A-"),
        (50.0, "B+"),
        (62.5, "B"),
        (75.0, "B-"),
        (87.5, "C+"),
        (100.0, "C"),
    ]
    level = "C"
    for bound, label in thresholds:
        if percentile <= bound:
            level = label
            break

    progress = max(8.0, min(100.0, 100.0 - percentile))
    return level, progress


def _format_number(value: int) -> str:
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    if value >= 10_000:
        return f"{value / 1_000:.1f}k"
    return f"{value:,}"


# ---------------------------------------------------------------------------
# SVG Renderers (Pure SVG, Gruvbox Theme, No <foreignObject>, Deterministic)
# ---------------------------------------------------------------------------


def render_stats_svg(metrics: dict[str, Any]) -> str:
    width, height = 495, 195
    title = html.escape(f"{metrics['display_name']}'s GitHub Stats")
    rank_label, rank_progress = calculate_rank(
        commits=metrics["total_commits"],
        prs=metrics["total_prs"],
        issues=metrics["total_issues"],
        reviews=metrics["total_reviews"],
        stars=metrics["total_stars"],
        followers=metrics["followers"],
    )

    # Crisp 16x16 Octicon-style paths
    icon_star = (
        "M8 .25a.75.75 0 0 1 .673.418l1.882 3.815 4.21.612a.75.75 0 0 1 "
        ".416 1.279l-3.046 2.97.719 4.192a.751.751 0 0 1-1.088.791L8 "
        "12.347l-3.766 1.98a.75.75 0 0 1-1.088-.79l.72-4.194L.818 "
        "6.374a.75.75 0 0 1 .416-1.28l4.21-.611L7.327.668A.75.75 0 0 1 8 .25Z"
    )
    icon_commit = (
        "M1.643 3.143L.427 1.927A.25.25 0 0 0 0 2.104V5.75c0 .138.112.25.25.25h3.646"
        "a.25.25 0 0 0 .177-.427L2.715 4.215a6.5 6.5 0 1 1-1.18 4.458.75.75 0 1 "
        "0-1.493.154 8.001 8.001 0 1 0 1.6-5.684ZM7.75 4a.75.75 0 0 1 .75.75v2.992"
        "l2.028.812a.75.75 0 0 1-.557 1.392l-2.5-1A.75.75 0 0 1 7 8.25v-3.5A.75.75 0 0 1 7.75 4Z"
    )
    icon_pr = (
        "M7.177 3.073L9.573.677A.25.25 0 0 1 10 .854v4.792a.25.25 0 0 1-.427.177"
        "L7.177 3.427a.25.25 0 0 1 0-.354ZM3.75 2.5a.75.75 0 1 0 0 1.5.75.75 0 0 "
        "0 0-1.5Zm-2.25.75a2.25 2.25 0 1 1 3 2.122v5.256a2.251 2.251 0 1 1-1.5 "
        "0V5.372A2.25 2.25 0 0 1 1.5 3.25ZM11 2.5h-1V4h1a1 1 0 0 1 1 1v5.628a2.251 "
        "2.251 0 1 0 1.5 0V5A2.5 2.5 0 0 0 11 2.5Zm1 10.25a.75.75 0 1 1 1.5 0 .75.75 0 0 1-1.5 0ZM3.75 12a.75.75 0 1 0 0 1.5.75.75 0 0 0 0-1.5Z"
    )
    icon_issue = (
        "M8 1.5a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13ZM0 8a8 8 0 1 1 16 0A8 8 0 0 1 0 8Z"
        "m9 3a1 1 0 1 1-2 0 1 1 0 0 1 2 0Zm-.25-6.25a.75.75 0 0 0-1.5 0v3.5a.75.75 0 0 0 1.5 0v-3.5Z"
    )
    icon_repo = (
        "M2 2.5A2.5 2.5 0 0 1 4.5 0h8.75a.75.75 0 0 1 .75.75v12.5a.75.75 0 0 1-.75.75"
        "h-2.5a.75.75 0 1 1 0-1.5h1.75v-2h-8a1 1 0 0 0-.714 1.7.75.75 0 0 1-1.072 1.05"
        "A2.495 2.495 0 0 1 2 11.5v-9Zm10.5-1V9h-8c-.356 0-.694.074-1 .208V2.5a1 1 0 0 1 1-1h8Z"
    )

    rows = [
        (icon_star, "Total Stars Earned:", _format_number(metrics["total_stars"])),
        (icon_commit, "Total Commits:", _format_number(metrics["total_commits"])),
        (icon_pr, "Total PRs:", _format_number(metrics["total_prs"])),
        (icon_issue, "Total Issues:", _format_number(metrics["total_issues"])),
        (icon_repo, "Active Repositories:", _format_number(metrics["total_repos"])),
    ]

    row_svg_parts: list[str] = []
    for idx, (icon_path, label, val) in enumerate(rows):
        y = 66 + idx * 25
        row_svg_parts.append(
            f'  <g transform="translate(25, {y})">\n'
            f'    <svg x="0" y="-12" width="16" height="16" viewBox="0 0 16 16" fill="{GRUVBOX["accent"]}">'
            f'<path fill-rule="evenodd" d="{icon_path}"/></svg>\n'
            f'    <text x="25" y="0" class="stat-label">{html.escape(label)}</text>\n'
            f'    <text x="235" y="0" class="stat-value" text-anchor="end">{html.escape(val)}</text>\n'
            f"  </g>"
        )

    cx, cy, radius = 405, 108, 42
    circumference = 2.0 * math.pi * radius
    arc_len = circumference * (rank_progress / 100.0)

    svg = f"""<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" fill="none" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="{title}">
  <title>{title}</title>
  <style>
    .header {{ font: 600 18px {FONT_FAMILY}; fill: {GRUVBOX["title"]}; }}
    .stat-label {{ font: 600 13.5px {FONT_FAMILY}; fill: {GRUVBOX["label"]}; }}
    .stat-value {{ font: 700 14px {FONT_FAMILY}; fill: {GRUVBOX["value"]}; }}
    .rank-text {{ font: 800 24px {FONT_FAMILY}; fill: {GRUVBOX["value"]}; }}
  </style>
  <rect x="0" y="0" width="{width}" height="{height}" rx="10" fill="{GRUVBOX["bg"]}"/>
  <text x="25" y="35" class="header">{title}</text>
{chr(10).join(row_svg_parts)}
  <g transform="translate({cx}, {cy})">
    <circle cx="0" cy="0" r="{radius}" stroke="{GRUVBOX["surface"]}" stroke-width="6" fill="none"/>
    <circle cx="0" cy="0" r="{radius}" stroke="{GRUVBOX["accent"]}" stroke-width="6" stroke-linecap="round" fill="none" stroke-dasharray="{arc_len:.2f} {circumference:.2f}" transform="rotate(-90)"/>
    <text x="0" y="8" class="rank-text" text-anchor="middle">{html.escape(rank_label)}</text>
  </g>
</svg>
"""
    _validate_svg(svg)
    return svg


def render_top_langs_svg(langs: list[dict[str, Any]]) -> str:
    width, height = 495, 225
    title = "Most Used Languages"
    cx, cy, radius, stroke_w = 96, 130, 56, 21
    circumference = 2.0 * math.pi * radius

    donut_parts: list[str] = []
    legend_parts: list[str] = []

    if not langs:
        donut_parts.append(
            f'  <circle cx="{cx}" cy="{cy}" r="{radius}" stroke="{GRUVBOX["surface"]}" '
            f'stroke-width="{stroke_w}" fill="none"/>'
        )
        legend_parts.append(
            f'  <text x="186" y="132" class="lang-name">No language data available yet.</text>'
        )
    else:
        cumulative = 0.0
        for item in langs:
            seg_len = (item["percent"] / 100.0) * circumference
            donut_parts.append(
                f'  <circle cx="{cx}" cy="{cy}" r="{radius}" fill="none" '
                f'stroke="{html.escape(item["color"])}" stroke-width="{stroke_w}" '
                f'stroke-dasharray="{seg_len:.2f} {circumference:.2f}" '
                f'stroke-dashoffset="{-cumulative:.2f}" '
                f'transform="rotate(-90 {cx} {cy})"/>'
            )
            cumulative += seg_len

        row_spacing = 26
        start_y = 66
        bar_x = 186
        bar_w = 284
        for idx, item in enumerate(langs):
            y = start_y + idx * row_spacing
            pct_str = f"{item['percent']:.2f}%"
            fill_w = max(2.0, (item["percent"] / 100.0) * bar_w)
            color = html.escape(item["color"])
            lname = html.escape(item["name"])
            tag = item.get("tag") or DEFAULT_LANG_TAGS.get(item["name"])
            tag_svg = (
                f' <tspan class="lang-tag">({html.escape(tag)})</tspan>'
                if tag
                else ""
            )
            legend_parts.append(
                f'  <g transform="translate({bar_x}, {y})">\n'
                f'    <circle cx="5" cy="-4" r="5" fill="{color}"/>\n'
                f'    <text x="16" y="0" class="lang-name">{lname}{tag_svg}</text>\n'
                f'    <text x="{bar_w}" y="0" class="lang-pct" text-anchor="end">{pct_str}</text>\n'
                f'    <rect x="0" y="6" width="{bar_w}" height="4" rx="2" fill="{GRUVBOX["surface"]}"/>\n'
                f'    <rect x="0" y="6" width="{fill_w:.2f}" height="4" rx="2" fill="{color}"/>\n'
                f"  </g>"
            )

    svg = f"""<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" fill="none" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="{title}">
  <title>{title}</title>
  <style>
    .header {{ font: 600 18px {FONT_FAMILY}; fill: {GRUVBOX["title"]}; }}
    .lang-name {{ font: 600 12.5px {FONT_FAMILY}; fill: {GRUVBOX["value"]}; }}
    .lang-tag {{ font: 500 10.5px {FONT_FAMILY}; fill: {GRUVBOX["subtle"]}; }}
    .lang-pct {{ font: 600 12px {FONT_FAMILY}; fill: {GRUVBOX["label"]}; }}
  </style>
  <rect x="0" y="0" width="{width}" height="{height}" rx="10" fill="{GRUVBOX["bg"]}"/>
  <text x="25" y="35" class="header">{title}</text>
{chr(10).join(donut_parts)}
{chr(10).join(legend_parts)}
</svg>
"""
    _validate_svg(svg)
    return svg


def _monotone_cubic_path(points: list[tuple[float, float]]) -> str:
    """Fritsch-Carlson monotone cubic Hermite interpolation to SVG cubic Bezier.

    Guarantees smooth curves that never overshoot above peaks or below y=0.
    """
    n = len(points)
    if n == 0:
        return ""
    if n == 1:
        return f"M {points[0][0]:.2f},{points[0][1]:.2f}"

    xs = [p[0] for p in points]
    ys = [p[1] for p in points]

    # Secant slopes
    deltas = []
    for i in range(n - 1):
        dx = xs[i + 1] - xs[i]
        deltas.append((ys[i + 1] - ys[i]) / dx if dx != 0 else 0.0)

    # Initial tangents
    m = [0.0] * n
    m[0] = deltas[0]
    m[-1] = deltas[-1]
    for i in range(1, n - 1):
        if deltas[i - 1] * deltas[i] <= 0:
            m[i] = 0.0
        else:
            m[i] = 0.5 * (deltas[i - 1] + deltas[i])

    # Fritsch-Carlson monotonicity adjustment
    for i in range(n - 1):
        if deltas[i] == 0.0:
            m[i] = 0.0
            m[i + 1] = 0.0
        else:
            alpha = m[i] / deltas[i]
            beta = m[i + 1] / deltas[i]
            hypot = math.hypot(alpha, beta)
            if hypot > 3.0:
                tau = 3.0 / hypot
                m[i] = tau * alpha * deltas[i]
                m[i + 1] = tau * beta * deltas[i]

    cmds = [f"M {xs[0]:.2f},{ys[0]:.2f}"]
    for i in range(n - 1):
        dx = xs[i + 1] - xs[i]
        c1x = xs[i] + dx / 3.0
        c1y = ys[i] + m[i] * dx / 3.0
        c2x = xs[i + 1] - dx / 3.0
        c2y = ys[i + 1] - m[i + 1] * dx / 3.0
        cmds.append(
            f"C {c1x:.2f},{c1y:.2f} {c2x:.2f},{c2y:.2f} {xs[i + 1]:.2f},{ys[i + 1]:.2f}"
        )
    return " ".join(cmds)


def _nice_y_max(raw_max: int) -> int:
    if raw_max <= 5:
        return 5
    # Round up to a multiple of 5 (or 10/25/50 for larger values) so 5 steps are integers
    if raw_max <= 25:
        step = 5
    elif raw_max <= 100:
        step = 10
    else:
        magnitude = 10 ** int(math.log10(raw_max))
        step = max(10, magnitude // 2)
    nice = int(math.ceil(raw_max / step) * step)
    # Ensure divisible by 5 so all 5 horizontal grid ticks are exact integers
    while nice % 5 != 0:
        nice += step
    return nice


def render_activity_graph_svg(
    days: list[tuple[datetime.date, int]],
    display_name: str,
) -> str:
    width, height = 840, 320
    left, right = 65.0, 810.0
    top, bottom = 75.0, 265.0
    plot_w = right - left
    plot_h = bottom - top

    total_31d = sum(c for _, c in days)
    raw_max = max((c for _, c in days), default=0)
    y_max = _nice_y_max(raw_max)

    title = html.escape(f"{display_name}'s Contribution Graph")
    subtitle = html.escape(f"Last 31 Days \u2022 {total_31d:,} Contributions")

    # Horizontal grid lines & Y-axis integer labels (5 steps)
    grid_parts: list[str] = []
    for step_idx in range(6):
        val = int(round((y_max / 5.0) * step_idx))
        y = bottom - (step_idx / 5.0) * plot_h
        grid_parts.append(
            f'  <line x1="{left:.1f}" y1="{y:.2f}" x2="{right:.1f}" y2="{y:.2f}" '
            f'stroke="{GRUVBOX["grid"]}" stroke-width="1" stroke-dasharray="3 3"/>'
        )
        grid_parts.append(
            f'  <text x="{left - 10:.1f}" y="{y + 4:.2f}" class="axis-label" '
            f'text-anchor="end">{val}</text>'
        )

    # Plot coordinates & X-axis labels
    n = max(len(days), 1)
    step_x = plot_w / max(n - 1, 1)
    points: list[tuple[float, float]] = []
    x_label_parts: list[str] = []
    point_parts: list[str] = []

    for idx, (day_date, count) in enumerate(days):
        x = left + idx * step_x
        y = bottom - (count / y_max) * plot_h
        points.append((x, y))

        # Subtle vertical grid line every 5 days (and endpoints)
        if idx % 5 == 0 or idx == n - 1:
            grid_parts.append(
                f'  <line x1="{x:.2f}" y1="{top:.1f}" x2="{x:.2f}" y2="{bottom:.1f}" '
                f'stroke="{GRUVBOX["grid"]}" stroke-width="1" stroke-opacity="0.45" stroke-dasharray="3 3"/>'
            )

        # Day labels: show Mon D on first day & 1st of month, otherwise day number
        if idx == 0 or day_date.day == 1:
            lbl = day_date.strftime("%b %-d") if os.name != "nt" else f"{day_date.strftime('%b')} {day_date.day}"
        else:
            lbl = str(day_date.day)
        x_label_parts.append(
            f'  <text x="{x:.2f}" y="{bottom + 18:.1f}" class="axis-label" '
            f'text-anchor="middle">{html.escape(lbl)}</text>'
        )
        point_parts.append(
            f'  <circle cx="{x:.2f}" cy="{y:.2f}" r="4" fill="{GRUVBOX["point"]}" '
            f'stroke="{GRUVBOX["bg"]}" stroke-width="1.5">'
            f"<title>{day_date.isoformat()}: {count} contributions</title></circle>"
        )

    line_d = _monotone_cubic_path(points)
    area_d = (
        f"{line_d} L {points[-1][0]:.2f},{bottom:.2f} L {points[0][0]:.2f},{bottom:.2f} Z"
        if points
        else ""
    )

    svg = f"""<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" fill="none" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="{title}">
  <title>{title}</title>
  <defs>
    <linearGradient id="areaGrad" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="{GRUVBOX["line"]}" stop-opacity="0.28"/>
      <stop offset="100%" stop-color="{GRUVBOX["line"]}" stop-opacity="0.02"/>
    </linearGradient>
  </defs>
  <style>
    .header {{ font: 600 18px {FONT_FAMILY}; fill: {GRUVBOX["title"]}; }}
    .subtitle {{ font: 600 12.5px {FONT_FAMILY}; fill: {GRUVBOX["label"]}; }}
    .axis-label {{ font: 500 10.5px {FONT_FAMILY}; fill: {GRUVBOX["muted"]}; }}
    .axis-title {{ font: 600 12px {FONT_FAMILY}; fill: {GRUVBOX["subtle"]}; }}
  </style>
  <rect x="0" y="0" width="{width}" height="{height}" rx="10" fill="{GRUVBOX["bg"]}"/>
  <text x="420" y="34" class="header" text-anchor="middle">{title}</text>
  <text x="420" y="54" class="subtitle" text-anchor="middle">{subtitle}</text>
{chr(10).join(grid_parts)}
  <path d="{area_d}" fill="url(#areaGrad)"/>
  <path d="{line_d}" fill="none" stroke="{GRUVBOX["line"]}" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>
{chr(10).join(point_parts)}
{chr(10).join(x_label_parts)}
  <text x="437.5" y="305" class="axis-title" text-anchor="middle">Days</text>
  <text x="20" y="170" class="axis-title" text-anchor="middle" transform="rotate(-90 20 170)">Contributions</text>
</svg>
"""
    _validate_svg(svg)
    return svg


def _validate_svg(svg_content: str) -> None:
    try:
        ET.fromstring(svg_content)
    except ET.ParseError as exc:
        raise ValueError(f"Generated invalid SVG XML: {exc}") from exc


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------


def _parse_csv_set(raw: str) -> set[str]:
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate Gruvbox-themed GitHub profile SVG stats cards."
    )
    parser.add_argument(
        "--username",
        default=os.environ.get("GITHUB_USERNAME", "LARRYKIPKURUI"),
        help="GitHub username (default: GITHUB_USERNAME env or LARRYKIPKURUI).",
    )
    parser.add_argument(
        "--output-dir",
        default=os.environ.get("OUTPUT_DIR", "assets"),
        help="Output directory for generated SVGs (default: assets).",
    )
    parser.add_argument(
        "--sample",
        action="store_true",
        help="Generate SVGs using deterministic sample data (offline mode).",
    )
    args = parser.parse_args()

    langs_count = int(os.environ.get("LANGS_COUNT", "6"))
    size_weight = float(os.environ.get("SIZE_WEIGHT", "0.5"))
    count_weight = float(os.environ.get("COUNT_WEIGHT", "0.5"))
    hide_langs = _parse_csv_set(os.environ.get("HIDE_LANGS", "html,css"))
    exclude_repos = _parse_csv_set(os.environ.get("EXCLUDE_REPOS", ""))
    include_collab_repos = (
        os.environ.get("INCLUDE_COLLAB_REPOS", "true").strip().lower() == "true"
    )

    if args.sample:
        metrics = build_sample_metrics(args.username)
    else:
        metrics = fetch_github_metrics(
            args.username,
            stats_token=os.environ.get("STATS_TOKEN") or None,
            fallback_token=os.environ.get("FALLBACK_TOKEN") or None,
            include_collab_repos=include_collab_repos,
            exclude_repos=exclude_repos,
        )

    top_langs = compute_top_languages(
        metrics["lang_bytes"],
        metrics["lang_repo_counts"],
        metrics["lang_colors"],
        langs_count=langs_count,
        size_weight=size_weight,
        count_weight=count_weight,
        hide_langs=hide_langs,
        repo_lang_bytes=metrics.get("repo_lang_bytes"),
        repo_activity=metrics.get("repo_activity"),
    )

    stats_svg = render_stats_svg(metrics)
    top_langs_svg = render_top_langs_svg(top_langs)
    activity_svg = render_activity_graph_svg(
        metrics["days_31"], metrics["display_name"]
    )

    os.makedirs(args.output_dir, exist_ok=True)
    outputs = {
        "stats.svg": stats_svg,
        "top-langs.svg": top_langs_svg,
        "activity-graph.svg": activity_svg,
    }
    for filename, content in outputs.items():
        path = os.path.join(args.output_dir, filename)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)

    print(
        f"Generated {', '.join(outputs.keys())} in '{args.output_dir}' "
        f"(source={metrics['source']}, includes_private={metrics['includes_private']}, "
        f"repos={metrics['total_repos']}, commits={metrics['total_commits']}, "
        f"stars={metrics['total_stars']}, top_langs={len(top_langs)})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
