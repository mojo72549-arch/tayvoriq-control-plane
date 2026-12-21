from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
import json, os, time, urllib.parse, urllib.request
from urllib.parse import urlparse
import tayvoriq_agent_trend_provider_v3 as provider
import tayvoriq_agent_research_http_v2 as http
base=provider.base
GDELT_URL="https://api.gdeltproject.org/api/v2/context/context"

def domain(url:str)->str:
    try:
        h=urlparse(url).netloc.casefold().split(":",1)[0]; return h[4:] if h.startswith("www.") else h
    except Exception: return ""

def source_pool()->list[dict[str,str]]:
    queries = [
        '(Stuttgart OR "Baden-Württemberg" OR Heilbronn OR Sindelfingen)',
        '(Wirtschaft OR Gesellschaft OR Verbraucher OR Bundesliga)',
        '(Gaming OR Videospiel OR Technologie OR "Künstliche Intelligenz")',
        '(Forschung OR Entdeckung OR Raumfahrt OR Naturereignis)',
    ]
    out=[]; seen=set(); started=time.monotonic()
    budget=float(os.getenv("TAYVORIQ_GDELT_BUDGET_SECONDS") or 12)
    per_call=float(os.getenv("TAYVORIQ_GDELT_TIMEOUT_SECONDS") or 8)
    def collect(query):
        # Context searches natively in the language selected by this URL parameter.
        # The DOC API's sourcelang operator is not a Context query operator.
        params = urllib.parse.urlencode({
            "query": query, "mode": "artlist", "maxrecords": 75, "format": "json",
            "timespan": "24H", "sort": "DateDesc", "searchlang": "german",
        })
        req=urllib.request.Request(f"{GDELT_URL}?{params}",headers={"User-Agent":"tayvoriq-agent-v3"})
        timeout=max(1.0,min(per_call,budget))
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                try:
                    payload = json.loads(resp.read())
                except ValueError:
                    print(json.dumps({"event": "gdelt_query_failed", "query": query,
                                      "error": "NON_JSON_RESPONSE", "status": resp.status,
                                      "content_type": resp.headers.get_content_type()}, ensure_ascii=False))
                    return []
        except Exception as exc:
            print(json.dumps({"event":"gdelt_query_failed","query":query,"error":http.summary(exc)},ensure_ascii=False))
            return []
        return payload.get("articles") or []

    with ThreadPoolExecutor(max_workers=len(queries)) as pool:
        results=list(pool.map(collect, queries))
    for articles in results:
        for item in articles:
            if not isinstance(item,dict): continue
            url=base.clean(item.get("url"),2000); title=base.clean(item.get("title"),500); context=base.clean(item.get("context") or item.get("snippet"),1600); host=base.clean(item.get("domain"),200) or domain(url)
            if not url.startswith(("https://","http://")) or not title or not context or not host or url in seen: continue
            if any(marker in url.casefold() for marker in base.BLOCKED_SOURCE_MARKERS): continue
            seen.add(url); out.append({"title":title,"context":context,"url":url,"domain":host,"seen_date":base.clean(item.get("seendate"),80),"source_country":base.clean(item.get("sourcecountry"),80),"language":base.clean(item.get("language"),80)})
        if len(out)>=100: break
    print(json.dumps({"event":"gdelt_context_pool","records":len(out),"independent_domains":len({x['domain'] for x in out}),"elapsed_seconds":round(time.monotonic()-started,2)},ensure_ascii=False)); return out[:100]
