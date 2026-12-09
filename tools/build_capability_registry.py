#!/usr/bin/env python3
"""Discover the live GitHub repository set and emit a capability registry snapshot.

This is inventory-backed discovery, not proof that a declared workflow/API call
actually executed. Runtime observations must be supplied separately.
"""
from __future__ import annotations
import argparse, json, os, re, sys, time, urllib.error, urllib.request
from datetime import datetime, timezone

API = "https://api.github.com"
HEADERS = {"Accept":"application/vnd.github+json","X-GitHub-Api-Version":"2022-11-28","User-Agent":"capability-registry-discovery"}
TOKEN = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
if TOKEN: HEADERS["Authorization"] = "Bearer " + TOKEN

def get(url):
    req=urllib.request.Request(url,headers=HEADERS)
    with urllib.request.urlopen(req,timeout=45) as r:
        return json.load(r), r.headers

def pages(url):
    page=1
    while True:
        data,_=get(url+("&" if "?" in url else "?")+f"per_page=100&page={page}")
        if not data: break
        yield from data
        if len(data)<100: break
        page+=1

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--owner",default="rtynbirf")
    ap.add_argument("--previous")
    ap.add_argument("--out",default="capability-registry.json")
    args=ap.parse_args()
    repos=list(pages(f"{API}/users/{args.owner}/repos?type=all"))
    components=[]; capabilities={}; edges=[]; repo_rows=[]
    for repo in repos:
        full=repo["full_name"]; branch=repo.get("default_branch")
        if not branch: continue
        try:
            ref,_=get(f"{API}/repos/{full}/git/ref/heads/{urllib.parse.quote(branch,safe='')}")
            sha=ref["object"]["sha"]
            tree,_=get(f"{API}/repos/{full}/git/trees/{sha}?recursive=1")
            entries=tree.get("tree",[])
        except Exception as e:
            repo_rows.append({"id":full,"default_branch":branch,"discovery_error":str(e)})
            continue
        workflows=sorted(x["path"] for x in entries if x["type"]=="blob" and x["path"].startswith(".github/workflows/"))
        scripts=sorted(x["path"] for x in entries if x["type"]=="blob" and re.search(r"(^|/)(scripts?|tools?)/|\.(py|sh|js|ts)$",x["path"],re.I))
        cid="repo:"+full
        components.append({"id":cid,"repository":full,"default_branch":branch,"subject_sha":sha,"archived":bool(repo.get("archived")),"provides":["repository.available"]+[f"workflow:{full}:{p}" for p in workflows],"workflow_files":workflows,"script_candidates":scripts[:300],"tree_truncated":bool(tree.get("truncated"))})
        repo_rows.append({"id":full,"sha":sha,"default_branch":branch,"archived":bool(repo.get("archived")),"workflow_count":len(workflows),"script_candidate_count":len(scripts),"tree_truncated":bool(tree.get("truncated"))})
        for path in workflows:
            capid=f"workflow:{full}:{path}"
            capabilities[capid]={"id":capid,"version":"discovered-v1","required":False,"evidence_max_age_seconds":86400,"kind":"workflow-declared"}
    capabilities["repository.available"]={"id":"repository.available","version":"discovered-v1","required":False,"evidence_max_age_seconds":86400,"kind":"repository-presence"}
    current={x["id"] for x in repo_rows}
    previous=set()
    if args.previous:
        with open(args.previous,encoding="utf-8") as f: previous={x["id"] for x in json.load(f).get("components",[])}
    result={"schema_version":1,"owner":args.owner,"generated_at":datetime.now(timezone.utc).isoformat().replace("+00:00","Z"),"discovery":{"repository_count":len(repo_rows),"successful_tree_scans":sum("sha" in x and not x.get("tree_truncated",False) for x in repo_rows),"failed_scans":sum("discovery_error" in x or x.get("tree_truncated",False) for x in repo_rows),"added":sorted(current-previous),"removed":sorted(previous-current),"tree_truncated":sum(x.get("tree_truncated",False) for x in repo_rows)},"capabilities":list(capabilities.values()),"components":components,"edges":edges,"repositories":repo_rows,"limitations":["Workflow files and script candidates are declared/static inventory only.","No HTTP, WebSocket, subprocess, dispatch, or artifact edge is considered observed without run-specific runtime evidence.","Workflow-to-workflow and script-to-API edges require a separate source scanner and runtime instrumentation."]}
    with open(args.out,"w",encoding="utf-8") as f: json.dump(result,f,ensure_ascii=False,indent=2); f.write("\n")
    print(json.dumps(result["discovery"],ensure_ascii=False))
    return 1 if result["discovery"]["failed_scans"] else 0
if __name__=="__main__":
    import urllib.parse
    raise SystemExit(main())
