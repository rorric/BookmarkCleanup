"""Loopback-only browser review for the classification CSV."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import sys
import threading
import webbrowser
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlparse

from . import config, profile_detect
from .config import CLASSIFICATION_REPORT, path_guard
from .report import COLUMNS, VALID_BUCKETS

MAX_REQUEST_BYTES = 10 * 1024 * 1024
_SAVE_LOCK = threading.Lock()


def read_report(report_path: Path = CLASSIFICATION_REPORT) -> list[dict[str, str]]:
    path = path_guard(report_path)
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames != COLUMNS:
            raise ValueError("classification report has an unexpected column layout")
        return list(reader)


def review_order(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """Keep row order stable while bringing manual-review items to the top."""
    return sorted(rows, key=lambda row: row.get("bucket") != "MANUAL_REVIEW")


def report_revision(report_path: Path = CLASSIFICATION_REPORT) -> str:
    """Hash the exact CSV bytes that define the current review snapshot."""
    path = path_guard(report_path)
    if not path.exists():
        return hashlib.sha256(b"").hexdigest()
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_report_snapshot(
    report_path: Path = CLASSIFICATION_REPORT,
) -> tuple[list[dict[str, str]], str]:
    """Read rows and the revision hash from one serialized file snapshot."""
    path = path_guard(report_path)
    with _SAVE_LOCK:
        if not path.exists():
            return [], hashlib.sha256(b"").hexdigest()
        content = path.read_bytes()
        revision = hashlib.sha256(content).hexdigest()
        reader = csv.DictReader(io.StringIO(content.decode("utf-8"), newline=""))
        if reader.fieldnames != COLUMNS:
            raise ValueError("classification report has an unexpected column layout")
        return list(reader), revision


def save_report(
    submitted_rows: list[dict],
    revision: str | None = None,
    report_path: Path = CLASSIFICATION_REPORT,
) -> tuple[int, list[str]]:
    """Persist only reviewer-editable fields, preserving every other CSV value."""
    path = path_guard(report_path)
    with _SAVE_LOCK:
        errors: list[str] = []
        current_rows = read_report(path)
        current_revision = report_revision(path)
        if revision is not None and revision != current_revision:
            return 0, [
                "The report changed since this tab loaded. Your unsaved edits are still visible; "
                "copy them, reload the report, and reapply them."
            ]

        current_urls = [row.get("url", "") for row in current_rows]
        if not all(
            isinstance(row, dict) and isinstance(row.get("url"), str)
            for row in submitted_rows
        ):
            return 0, ["Every review row must contain a string URL."]
        submitted_urls = [row["url"] for row in submitted_rows]

        if len(set(current_urls)) != len(current_urls):
            return 0, ["The report contains duplicate URLs; refusing an ambiguous save."]
        if Counter(submitted_urls) != Counter(current_urls):
            return 0, ["Review submission must contain every report row exactly once."]

        edits_by_url = {row["url"]: row for row in submitted_rows}
        updated_rows: list[dict[str, str]] = []
        categories = config.get_categories()
        for original in current_rows:
            url = original["url"]
            edit = edits_by_url[url]
            bucket = str(edit.get("bucket") or "").strip()
            category = str(edit.get("category") or "").strip()
            title = str(edit.get("title") or "").strip()
            row_errors: list[str] = []
            if bucket not in VALID_BUCKETS:
                row_errors.append(f"{url}: invalid bucket {bucket!r}")
            if category and category not in categories:
                row_errors.append(f"{url}: invalid category {category!r}")
            if bucket in {"BOOKMARK", "ARTICLE"} and category not in categories:
                row_errors.append(f"{url}: choose a category for {bucket}")
            if not title:
                row_errors.append(f"{url}: title cannot be empty")
            if row_errors:
                errors.extend(row_errors)
                continue

            updated = dict(original)
            updated["bucket"] = bucket
            updated["category"] = category
            updated["tags"] = "; ".join(
                tag.strip()
                for tag in str(edit.get("tags") or "").split(";")
                if tag.strip()
            )
            updated["title"] = title
            updated_rows.append(updated)

        if errors:
            return 0, errors

        temp = path_guard(path.with_name(path.name + ".tmp"))
        with temp.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=COLUMNS)
            writer.writeheader()
            writer.writerows(updated_rows)
        os.replace(temp, path)
        return len(updated_rows), []


def save_categories(
    submitted_categories: object,
    revision: str,
    report_path: Path = CLASSIFICATION_REPORT,
) -> tuple[tuple[tuple[str, str], ...], list[str]]:
    """Persist category names unless the settings changed or saved rows would become invalid."""
    with _SAVE_LOCK:
        try:
            if revision != config.categories_revision():
                return (), ["Category settings changed in another tab; reload before saving."]
            categories = config.validate_category_records(submitted_categories)
            current_rows = read_report(report_path)
        except (OSError, ValueError) as exc:
            return (), [str(exc)]

        proposed = {name for _, name in categories}
        in_use = {
            row.get("category", "").strip()
            for row in current_rows
            if row.get("category", "").strip()
        }
        invalidated = sorted(in_use - proposed)
        if invalidated:
            return (), [
                "Reassign saved bookmarks before removing or renaming these categories: "
                + ", ".join(invalidated)
            ]

        try:
            config.save_category_records(
                [{"id": category_id, "name": name} for category_id, name in categories]
            )
        except (OSError, ValueError) as exc:
            return (), [str(exc)]
        return categories, []


_PAGE = r"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>BookmarkCleanup Review</title>
<style>
body{margin:0;background:#111827;color:#e5e7eb;font:15px system-ui,sans-serif}
header{position:sticky;top:0;background:#1f2937;padding:12px;border-bottom:1px solid #4b5563;z-index:2}
h1{font-size:20px;margin:0 0 8px}.controls{display:flex;flex-wrap:wrap;gap:8px}
input,button{padding:7px;border:1px solid #6b7280;border-radius:5px;background:#111827;color:inherit}
button{cursor:pointer}button.primary{background:#2563eb}#status{min-height:1.5em;color:#93c5fd}
.pill-group{display:flex;flex-wrap:wrap;gap:5px;align-items:center}
.pill-group button{border-radius:999px;padding:5px 9px;font-size:13px;background:#111827}
.pill-group button[aria-pressed="true"]{background:#2563eb;border-color:#93c5fd;color:white}
.pill-group.compact button{font-size:12px;padding:4px 8px}
.category-pills{max-width:270px}.category-pills button{max-width:260px}
#category-manager{padding:10px 12px;background:#1f2937;border-bottom:1px solid #4b5563}
#category-list{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:6px;margin:10px 0}
.category-entry{display:flex;gap:6px}.category-entry input{flex:1;min-width:0}
table{width:100%;border-collapse:collapse}th{position:sticky;top:100px;background:#374151}
th,td{padding:8px;border-bottom:1px solid #374151;text-align:left;vertical-align:top}
td.title input{width:190px}td.tags input{width:150px}td.url{max-width:320px;overflow-wrap:anywhere}
tr.manual{background:#713f121c}
tr[tabindex]{outline:none}tr[tabindex]:focus{outline:3px solid #60a5fa;outline-offset:-3px}
</style></head>
<body><header>
<h1>BookmarkCleanup Review</h1>
<div class="controls">
<input id="search" type="search" placeholder="Search title, URL, folder, category">
<div id="filter" class="pill-group compact" aria-label="Filter by bucket"></div>
<div id="bulk" class="pill-group compact" aria-label="Bulk classification"></div>
<button id="apply">Apply to checked</button><button id="save" class="primary">Save all changes</button>
</div><div id="status"></div></header>
<details id="category-manager"><summary>Manage categories</summary>
<p>Add, rename, or remove categories. Reassign saved bookmarks before removing a category in use.</p>
<div id="category-list"></div>
<div class="controls"><input id="new-category" maxlength="100" placeholder="New category name">
<button id="add-category">Add category</button><button id="save-categories">Save categories</button></div>
</details>
<table><thead><tr><th><input id="all" type="checkbox" title="Select visible rows"></th>
<th>Title</th><th>Bucket</th><th>Category</th><th>Tags</th><th>URL</th>
<th>Flags / Status</th><th>Original folder</th></tr></thead><tbody id="rows"></tbody></table>
<script>
const BUCKETS=["BOOKMARK","ARTICLE","MANUAL_REVIEW","Dead_Unarchived"];
let categories=[];let categoryDraft=[];let categoryRevision=null;
let rows=[];let revision=null;let activeUrl=null;const selected=new Set();
const esc=value=>String(value??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const pills=(field,values,current,extra="")=>`<div class="pill-group ${extra}" role="group" aria-label="${esc(field)}">${values.map(v=>{
 const label=v||"(uncategorized)";
 return `<button type="button" data-field="${esc(field)}" data-value="${esc(v)}" aria-pressed="${v===current?"true":"false"}">${esc(label)}</button>`;
 }).join("")}</div>`;
function safeHref(value){try{const u=new URL(value);return ["http:","https:"].includes(u.protocol)?u.href:""}catch{return ""}}
function renderCategories(){
 document.querySelector("#category-list").innerHTML=categoryDraft.map((category,i)=>
  `<div class="category-entry"><input data-category-index="${i}" value="${esc(category.name)}" maxlength="100">
  <button data-remove-category="${i}" aria-label="Remove ${esc(category.name)}">Remove</button></div>`
 ).join("");
}
function visibleRows(){
 const term=document.querySelector("#search").value.toLowerCase(),bucket=document.querySelector("#filter button[aria-pressed='true']")?.dataset.value||"";
 return [...rows].sort((a,b)=>Number(b.bucket==="MANUAL_REVIEW")-Number(a.bucket==="MANUAL_REVIEW")).filter(r=>{
  const text=`${r.title} ${r.url} ${r.original_folder} ${r.category}`.toLowerCase();
  return (!term||text.includes(term))&&(!bucket||r.bucket===bucket);
 });
}
function focusActiveRow(preferredUrl){
 requestAnimationFrame(()=>{
  const target=[...document.querySelectorAll("#rows tr")].find(tr=>tr.dataset.url===preferredUrl)
   ||document.querySelector("#rows tr");
  if(target){activeUrl=target.dataset.url;target.focus();}
 });
}
function render(focusUrl){
 const term=document.querySelector("#search").value.toLowerCase(),bucket=document.querySelector("#filter button[aria-pressed='true']")?.dataset.value||"";
 const body=document.querySelector("#rows");
 body.innerHTML=rows.map((r,i)=>({r,i})).sort((a,b)=>
   Number(b.r.bucket==="MANUAL_REVIEW")-Number(a.r.bucket==="MANUAL_REVIEW")
 ).map(({r,i})=>{
   const text=`${r.title} ${r.url} ${r.original_folder} ${r.category}`.toLowerCase();
   if((term&&!text.includes(term))||(bucket&&r.bucket!==bucket))return "";
   const href=safeHref(r.final_or_wayback_url||r.url);
   const url=href?`<a href="${esc(href)}" target="_blank" rel="noopener">${esc(r.url)}</a>`:esc(r.url);
   return `<tr data-index="${i}" data-url="${esc(r.url)}" tabindex="0" aria-label="Review ${esc(r.title)}" class="${r.bucket==="MANUAL_REVIEW"?"manual":""}">
   <td><input class="check" type="checkbox"${selected.has(r.url)?" checked":""}></td>
   <td class="title"><input data-field="title" value="${esc(r.title)}"></td>
   <td>${pills("bucket",BUCKETS,r.bucket,"compact")}</td>
   <td>${pills("category",["",...categories],r.category,"category-pills")}</td>
   <td class="tags"><input data-field="tags" value="${esc(r.tags)}"></td>
   <td class="url">${url}</td><td>${esc(r.flags)}<br>Status ${esc(r.http_status)}</td>
   <td>${esc(r.original_folder)}</td></tr>`;
 }).join("");
 const visible=[...body.querySelectorAll("tr")];
 document.querySelector("#all").checked=visible.length>0&&visible.every(tr=>tr.querySelector(".check").checked);
 if(focusUrl!==undefined)focusActiveRow(focusUrl);
}
async function load(){
 try{
  const categoryResponse=await fetch("/api/categories");if(!categoryResponse.ok)throw Error(await categoryResponse.text());
  const categoryPayload=await categoryResponse.json();categoryDraft=categoryPayload.categories;
  categories=categoryDraft.map(category=>category.name);categoryRevision=categoryPayload.revision;renderCategories();
  const response=await fetch("/api/report");if(!response.ok)throw Error(await response.text());
  const payload=await response.json();rows=payload.rows;revision=payload.revision;render();document.querySelector("#status").textContent=`${rows.length} items loaded; manual review is shown first.`;
 }catch(error){document.querySelector("#status").textContent=`Unable to load report: ${error.message}`;}
}
document.querySelector("#filter").innerHTML=pills("filter",["",...BUCKETS],"");
document.querySelector("#filter").querySelector("button").textContent="All buckets";
document.querySelector("#bulk").innerHTML=pills("bulk",BUCKETS,"");
document.querySelector("#rows").addEventListener("input",event=>{
 const tr=event.target.closest("tr"),field=event.target.dataset.field;if(tr&&field)rows[Number(tr.dataset.index)][field]=event.target.value;
});
document.querySelector("#rows").addEventListener("click",event=>{
 const button=event.target.closest("button[data-field]");if(!button)return;
 const tr=button.closest("tr");if(!tr)return;
 const field=button.dataset.field,value=button.dataset.value;
 rows[Number(tr.dataset.index)][field]=value;
 render(tr.dataset.url);
});
document.querySelector("#rows").addEventListener("change",event=>{
 const tr=event.target.closest("tr");if(!tr)return;
 if(event.target.classList.contains("check")){const url=rows[Number(tr.dataset.index)].url;event.target.checked?selected.add(url):selected.delete(url);return}
 const field=event.target.dataset.field;if(field)rows[Number(tr.dataset.index)][field]=event.target.value;
});
document.querySelector("#category-list").addEventListener("input",event=>{
 const index=Number(event.target.dataset.categoryIndex);if(Number.isInteger(index))categoryDraft[index].name=event.target.value;
});
document.querySelector("#category-list").addEventListener("click",event=>{
 const button=event.target.closest("[data-remove-category]");if(!button)return;
 categoryDraft.splice(Number(button.dataset.removeCategory),1);renderCategories();
});
document.querySelector("#add-category").addEventListener("click",()=>{
 const input=document.querySelector("#new-category"),name=input.value.trim(),status=document.querySelector("#status");
 if(!name){status.textContent="Enter a category name first.";return}
 if(categoryDraft.some(category=>category.name.toLowerCase()===name.toLowerCase())){status.textContent="That category already exists.";return}
 categoryDraft.push({id:`custom-${crypto.randomUUID()}`,name});input.value="";renderCategories();status.textContent="Category added; save categories to apply it.";
});
document.querySelector("#save-categories").addEventListener("click",async()=>{
 const status=document.querySelector("#status");status.textContent="Saving categories…";
 try{
  const response=await fetch("/api/categories",{method:"POST",headers:{"Content-Type":"application/json"},
   body:JSON.stringify({revision:categoryRevision,categories:categoryDraft})});
  const result=await response.json();
  if(!response.ok){status.textContent=`Category save failed: ${(result.errors||[result.error||response.statusText]).join("; ")}`;return}
  categoryDraft=result.categories;categories=categoryDraft.map(category=>category.name);categoryRevision=result.revision;
  renderCategories();render();status.textContent=`Saved ${categories.length} categories.`;
 }catch(error){status.textContent=`Category save failed: ${error.message}`;}
});
document.querySelector("#search").addEventListener("input",render);
document.querySelector("#filter").addEventListener("click",event=>{
 const button=event.target.closest("button[data-field='filter']");if(!button)return;
 document.querySelectorAll("#filter button").forEach(pill=>pill.setAttribute("aria-pressed",pill===button?"true":"false"));
 render();
});
document.querySelector("#all").addEventListener("change",event=>document.querySelectorAll("#rows tr").forEach(tr=>{
 const check=tr.querySelector(".check"),url=rows[Number(tr.dataset.index)].url;check.checked=event.target.checked;
 event.target.checked?selected.add(url):selected.delete(url);
}));
document.querySelector("#bulk").addEventListener("click",event=>{
 const button=event.target.closest("button[data-field='bulk']");if(!button)return;
 document.querySelectorAll("#bulk button").forEach(pill=>pill.setAttribute("aria-pressed",pill===button?"true":"false"));
});
document.querySelector("#apply").addEventListener("click",()=>{const bucket=document.querySelector("#bulk button[aria-pressed='true']")?.dataset.value||"";if(!bucket)return;
 rows.forEach(r=>{if(selected.has(r.url))r.bucket=bucket});render();});
document.querySelector("#save").addEventListener("click",async()=>{
 const status=document.querySelector("#status");status.textContent="Saving…";
 try{const response=await fetch("/api/report",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({revision,rows})});
  const result=await response.json();
  if(response.ok){revision=result.revision;status.textContent=`Saved ${result.saved} items. Run --approve when ready.`;}
  else{status.textContent=`Save failed: ${result.errors.join("; ")}`;}
 }catch(error){status.textContent=`Save failed: ${error.message}`;}
});
document.addEventListener("keydown",event=>{
 if(!(event.target instanceof Element))return;
 const tr=event.target.closest("tr");if(!tr||["INPUT","SELECT","TEXTAREA","BUTTON"].includes(event.target.tagName)||event.ctrlKey||event.metaKey||event.altKey)return;
 const bucket={b:"BOOKMARK",a:"ARTICLE",m:"MANUAL_REVIEW",d:"Dead_Unarchived"}[event.key.toLowerCase()];
 if(bucket){
  const visible=visibleRows(),url=rows[Number(tr.dataset.index)].url;
  const position=visible.findIndex(row=>row.url===url);
  rows[Number(tr.dataset.index)].bucket=bucket;
  const remaining=visibleRows();
  const next=remaining[Math.min(Math.max(position,0),remaining.length-1)];
  render(next?next.url:undefined);
 }
});
load();
</script></body></html>"""


class _ReviewHandler(BaseHTTPRequestHandler):
    def _local_request(self) -> bool:
        host = f"127.0.0.1:{self.server.server_port}"
        origin = self.headers.get("Origin")
        return self.headers.get("Host", "").lower() == host and (
            origin is None or origin == f"http://{host}"
        )

    def _json(self, status: int, data: object) -> None:
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if not self._local_request():
            self.send_error(403)
        elif urlparse(self.path).path == "/api/report":
            try:
                rows, revision = read_report_snapshot()
                self._json(200, {"revision": revision, "rows": rows})
            except (OSError, ValueError) as exc:
                self._json(500, {"error": str(exc)})
        elif urlparse(self.path).path == "/api/categories":
            try:
                self._json(200, {
                    "categories": [
                        {"id": category_id, "name": name}
                        for category_id, name in config.get_category_records()
                    ],
                    "revision": config.categories_revision(),
                })
            except (OSError, ValueError) as exc:
                self._json(500, {"error": str(exc)})
        elif urlparse(self.path).path == "/":
            self._html(_PAGE)
        else:
            self.send_error(404)

    def _html(self, page: str) -> None:
        body = page.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
            "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        if not self._local_request():
            self.send_error(403)
            return
        endpoint = urlparse(self.path).path
        if endpoint not in {"/api/report", "/api/categories"}:
            self.send_error(404)
            return
        if self.headers.get_content_type() != "application/json":
            self._json(415, {"errors": ["Content-Type must be application/json"]})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > MAX_REQUEST_BYTES:
                raise ValueError("invalid review payload size")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("expected a review payload object")
            revision = payload.get("revision")
            if endpoint == "/api/categories":
                categories = payload.get("categories")
                if not isinstance(revision, str) or not revision:
                    raise ValueError("A category revision is required; reload the page.")
                saved_categories, errors = save_categories(categories, revision)
                if errors:
                    conflict = "changed in another tab" in errors[0]
                    self._json(409 if conflict else 400, {"saved": False, "errors": errors})
                    return
                self._json(200, {
                    "saved": True,
                    "categories": [
                        {"id": category_id, "name": name}
                        for category_id, name in saved_categories
                    ],
                    "revision": config.categories_revision(),
                })
                return
            rows = payload.get("rows")
            if not isinstance(revision, str) or not revision:
                raise ValueError("A report revision is required; reload the report.")
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise ValueError("expected a list of review rows")
            saved, errors = save_report(rows, revision=revision)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError, OSError) as exc:
            self._json(400, {"saved": 0, "errors": [str(exc)]})
            return
        if errors:
            conflict = "changed since this tab loaded" in errors[0]
            self._json(409 if conflict else 400, {"saved": saved, "errors": errors})
            return
        _, new_revision = read_report_snapshot()
        self._json(200, {
            "saved": saved,
            "errors": [],
            "revision": new_revision,
        })

    def log_message(self, fmt: str, *args) -> None:
        return


def start_review_server(port: int = 8765) -> None:
    """Open the review UI, listening exclusively on IPv4 loopback."""
    server = ThreadingHTTPServer(("127.0.0.1", port), _ReviewHandler)
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"BookmarkCleanup review: {url}")
    print("Press Ctrl+C to stop the local review server.")
    webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


_PROFILE_PAGE = r"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Select Edge Profile - BookmarkCleanup</title>
<style>
body{margin:0;background:#111827;color:#e5e7eb;font:15px system-ui,sans-serif}
header,main{max-width:900px;margin:auto;padding:20px}
header{border-bottom:1px solid #4b5563}
h1{font-size:22px;margin:0 0 8px}p{color:#cbd5e1}
.pill-group{display:flex;flex-wrap:wrap;gap:8px;margin:16px 0}
button{padding:9px 14px;border:1px solid #6b7280;border-radius:999px;background:#111827;color:inherit;cursor:pointer}
button[aria-pressed="true"],button.primary{background:#2563eb;border-color:#93c5fd;color:white}
button:disabled{opacity:.55;cursor:not-allowed}
#preview{padding:16px;background:#1f2937;border:1px solid #4b5563;border-radius:12px}
#preview h2{font-size:17px;margin:0 0 8px}#recent{padding-left:22px}
#recent li{margin:10px 0;overflow-wrap:anywhere}
.date{display:block;color:#9ca3af;font-size:13px}
#status{min-height:1.5em;color:#93c5fd}
</style></head>
<body><header>
<h1>Select an Edge profile</h1>
<p>Preview the bookmark count and recent additions from the import scope. Favorites-bar entries are not included.</p>
<div id="profiles" class="pill-group" role="group" aria-label="Edge profiles"></div>
</header><main>
<section id="preview" aria-live="polite"><p>Loading profiles…</p></section>
<p><button id="use-profile" class="primary" disabled>Use selected profile and start audit</button></p>
<p id="status" role="status"></p>
</main><script>
let profiles=[];let selected=null;
const profileButtons=document.querySelector("#profiles");
const preview=document.querySelector("#preview");
const useButton=document.querySelector("#use-profile");
const status=document.querySelector("#status");
function renderProfiles(){
 profileButtons.replaceChildren();
 for(const profile of profiles){
  const button=document.createElement("button");
  button.type="button";button.textContent=`${profile.name} (${profile.folder})`;
  button.setAttribute("aria-pressed",String(profile.folder===selected));
  button.addEventListener("click",()=>selectProfile(profile));
  profileButtons.append(button);
 }
 if(!profiles.length)preview.textContent="No Edge profiles with bookmarks were found.";
}
async function selectProfile(profile){
 selected=profile.folder;useButton.disabled=true;renderProfiles();
 preview.textContent="Loading bookmark preview…";status.textContent="";
 try{
  const response=await fetch(`/api/profile-preview?folder=${encodeURIComponent(profile.folder)}`);
  const data=await response.json();if(!response.ok)throw Error(data.error||response.statusText);
  if(selected!==profile.folder)return;
  preview.replaceChildren();
  const heading=document.createElement("h2");
  heading.textContent=`${data.bookmark_count} bookmarks in other/synced`;
  preview.append(heading);
  const list=document.createElement("ol");list.id="recent";
  for(const bookmark of data.recent_bookmarks){
   const item=document.createElement("li");item.textContent=bookmark.title;
   const url=document.createElement("span");url.textContent=bookmark.url;url.className="date";item.append(url);
   if(bookmark.date_added){const date=document.createElement("time");date.textContent=bookmark.date_added;date.className="date";item.append(date);}
   list.append(item);
  }
  if(!data.recent_bookmarks.length){const empty=document.createElement("p");empty.textContent="No dated bookmarks available.";preview.append(empty);}
  else{preview.append(list);}
  useButton.disabled=false;
 }catch(error){if(selected===profile.folder)preview.textContent=`Could not load preview: ${error.message}`;}
}
async function loadProfiles(){
 try{
  const response=await fetch("/api/profiles");const data=await response.json();
  if(!response.ok)throw Error(data.error||response.statusText);
  profiles=data.profiles;renderProfiles();
 }catch(error){preview.textContent=`Could not load profiles: ${error.message}`;}
}
useButton.addEventListener("click",async()=>{
 if(!selected)return;
 useButton.disabled=true;status.textContent="Starting the audit…";
 try{
  const response=await fetch("/api/profile-run",{method:"POST",headers:{"Content-Type":"application/json"},
   body:JSON.stringify({profile:selected})});
  const result=await response.json();if(!response.ok)throw Error(result.error||response.statusText);
  status.textContent="Audit running…";
  const poll=async()=>{
   try{
    const jobResponse=await fetch("/api/profile-job");const job=await jobResponse.json();
    if(job.status==="complete"){location.reload();return;}
    if(job.status==="failed"){status.textContent=`Audit failed: ${job.message}`;useButton.disabled=false;return;}
    window.setTimeout(poll,1000);
   }catch(error){status.textContent=`Waiting for audit status: ${error.message}`;window.setTimeout(poll,1500);}
  };
  poll();
 }catch(error){status.textContent=`Could not start audit: ${error.message}`;useButton.disabled=false;}
});
loadProfiles();
</script></body></html>"""


def _profile_review_handler(
    edge_data_dir: Path,
    run_profile: Callable[[str], int],
) -> type[_ReviewHandler]:
    """Create a review handler that can preview profiles and run an explicit selection."""
    state = {"status": "idle", "profile": None, "message": ""}
    state_lock = threading.Lock()

    class _ProfileReviewHandler(_ReviewHandler):
        def do_GET(self) -> None:
            if not self._local_request():
                self.send_error(403)
                return
            endpoint = urlparse(self.path).path
            if endpoint == "/api/profiles":
                try:
                    profiles = profile_detect.detect_profiles(edge_data_dir)
                    self._json(200, {
                        "profiles": [
                            {"folder": p.folder, "name": p.name, "bookmark_count": p.bookmark_count}
                            for p in profiles
                        ]
                    })
                except OSError as exc:
                    self._json(500, {"error": str(exc)})
                return
            if endpoint == "/api/profile-preview":
                folder = parse_qs(urlparse(self.path).query).get("folder", [""])[0]
                profile = next(
                    (p for p in profile_detect.detect_profiles(edge_data_dir) if p.folder == folder),
                    None,
                )
                if profile is None:
                    self._json(404, {"error": "Profile not found."})
                    return
                try:
                    self._json(200, profile_detect.profile_preview(edge_data_dir, profile))
                except (OSError, ValueError) as exc:
                    self._json(400, {"error": str(exc)})
                return
            if endpoint == "/api/profile-job":
                with state_lock:
                    job = dict(state)
                self._json(200, job)
                return
            if endpoint == "/":
                with state_lock:
                    page = _PAGE if state["status"] == "complete" else _PROFILE_PAGE
                self._html(page)
                return
            super().do_GET()

        def do_POST(self) -> None:
            if not self._local_request():
                self.send_error(403)
                return
            if urlparse(self.path).path != "/api/profile-run":
                super().do_POST()
                return
            if self.headers.get_content_type() != "application/json":
                self._json(415, {"error": "Content-Type must be application/json"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > MAX_REQUEST_BYTES:
                    raise ValueError("invalid profile selection size")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                folder = payload.get("profile") if isinstance(payload, dict) else None
                if not isinstance(folder, str) or not folder:
                    raise ValueError("Choose a profile before starting the audit.")
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
                self._json(400, {"error": str(exc)})
                return

            profile = next(
                (p for p in profile_detect.detect_profiles(edge_data_dir) if p.folder == folder),
                None,
            )
            if profile is None:
                self._json(404, {"error": "Profile not found."})
                return
            if config.CLASSIFICATION_REPORT.exists():
                self._json(409, {"error": "A review report already exists; refusing to overwrite it."})
                return
            with state_lock:
                if state["status"] in {"running", "complete"}:
                    self._json(409, {"error": "An audit has already started for this review session."})
                    return
                state.update(status="running", profile=profile.folder, message="")
            self._json(202, {"started": True})

            def execute() -> None:
                try:
                    result = run_profile(profile.folder)
                except Exception as exc:
                    print(f"Profile audit failed: {exc}", file=sys.stderr, flush=True)
                    with state_lock:
                        state.update(status="failed", message=str(exc))
                    return
                with state_lock:
                    if result == 0:
                        state.update(status="complete", message="")
                    else:
                        state.update(status="failed", message=f"Audit exited with status {result}.")

            threading.Thread(target=execute, daemon=True).start()

    return _ProfileReviewHandler


def start_profile_review_server(
    edge_data_dir: Path,
    run_profile: Callable[[str], int],
    port: int = 8765,
) -> None:
    """Show a profile picker before the audit, listening exclusively on IPv4 loopback."""
    handler = _profile_review_handler(edge_data_dir, run_profile)
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"BookmarkCleanup profile selection: {url}")
    print("Press Ctrl+C to stop the local profile selector.")
    webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
