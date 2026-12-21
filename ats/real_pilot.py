"""Three private open jobs, three real applications each. Explicit opt-in."""
import argparse
import hashlib
import json
import sqlite3
from collections import Counter
from contextlib import nullcontext
import psycopg
from .pilot import Client, Stop, catalog
from .compare import load_jobs
from .config import ROOT, settings
from .db import connected
from .referrals import connection_settings
from .fields import norm

def rel(kind, ident):
    return {"data": {"type": kind, "id": str(ident)}}

def submit(client, db, marker, body):
    digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    old = db.execute("SELECT digest, remote FROM writes WHERE marker=?", (marker,)).fetchone()
    if old:
        if old[0] != digest or not old[1]:
            raise Stop("Changed or uncertain write: " + marker)
        return old[1]
    db.execute("INSERT INTO writes VALUES (?, ?, NULL)", (marker, digest))
    db.commit()
    data = client.request(body["data"]["type"], body)["data"]
    remote = str(data["id"])
    db.execute("UPDATE writes SET remote=? WHERE marker=?", (remote, marker))
    db.commit()
    return remote

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--apply", metavar="SUBDOMAIN")
    args = p.parse_args()
    cfg = settings("PINPOINT_SUBDOMAIN", "PINPOINT_API_KEY", "JOBVITE_BASE_URL", "JOBVITE_API_KEY", "JOBVITE_API_SECRET")
    client = Client(cfg["PINPOINT_SUBDOMAIN"], cfg["PINPOINT_API_KEY"])
    if args.apply and args.apply != client.tenant:
        raise Stop("Wrong destination")
    folder = ROOT / "private" / ("real-pilot-" + client.tenant)
    folder.mkdir(parents=True, exist_ok=True)
    jobs = load_jobs(cfg)
    ref = connection_settings(cfg)
    tunnel = connected(ref) if ref["MODE"] == "ssh" else nullcontext(ref["DB_PORT"])
    with tunnel as port:
        with psycopg.connect(host="127.0.0.1", port=port, dbname=ref["DB_NAME"], user=ref["DB_USER"], password=ref["DB_PASSWORD"], options="-c default_transaction_read_only=on -c statement_timeout=60000") as db:
            rows = db.execute("""
                SELECT DISTINCT ON (job_eid,candidate_eid) job_eid, candidate_eid,
                application_eid, first_name,last_name,email,mobile,workflow_state,raw_payload - 'application'
                FROM public.jobvite_applications
                WHERE job_eid=ANY(%s) AND candidate_eid IS NOT NULL AND candidate_eid <> ''
                AND sent_date <= now() AND lower(workflow_state)='new'
                AND last_updated_date >= now() - interval '6 months'
                ORDER BY job_eid,candidate_eid,sent_date,application_eid
            """, (list(jobs),)).fetchall()
    grouped = {}
    reasons = Counter()
    print("Recent New distinct application rows:", len(rows))
    print("Pilot contact policy: synthetic emails, no phone numbers")
    for key,cid,aid,first,last,email,phone,state,raw in rows:
        raw = raw or {}
        attrs = dict(first_name=first,last_name=last,email="migration-"+hashlib.sha256(str(aid).encode()).hexdigest()[:20]+"@example.invalid",address1=raw.get("address"),town=raw.get("city"),country=raw.get("countryName") or raw.get("country"),postcode=raw.get("postalCode"),skip_notifications_on_create=True)
        if not all(str(attrs[k] or "").strip() for k in ("first_name","last_name","email","address1","town","country")):
            reasons["candidate missing required fields"] += 1
            continue
        if not attrs["postcode"]:
            attrs.pop("postcode")
        if raw.get("address2"):
            attrs["address2"]=raw["address2"]
        # Do not transfer real phone numbers in the pilot.
        grouped.setdefault(key,[]).append((aid,attrs))
    wfbody = client.request("hiring_workflows?include=stages")
    stages = {str(x["id"]):x["attributes"] for x in wfbody.get("included",[]) if x["type"]=="stages"}
    workflows = wfbody["data"]
    print("Jobs with three complete candidates:", sum(len(v)>=3 for v in grouped.values()))
    plan=[]
    cache={}
    workflow_map={"general support":"support","global support":"support","presenter / shuffler - video first":"game presenter / shuffler","presenter / shuffler":"game presenter / shuffler"}
    for key,job in jobs.items():
        if len(grouped.get(key,[]))<3:
            reasons["fewer than three complete candidates"] += 1
            continue
        title=job.get("title")
        desc=job.get("description")
        employment={"permanent":"full_time","full time":"full_time","part time":"part_time"}.get(norm(job.get("jobType")))
        if not title or not desc or not employment:
            reasons["missing title, description or employment mapping"] += 1
            continue
        matches=[w for w in workflows if norm(w["attributes"]["name"])==workflow_map.get(norm(job.get("workflow")),norm(job.get("workflow")))]
        if len(matches)!=1:
            reasons["workflow mismatch"] += 1
            continue
        wf=matches[0]
        if not any(norm(stages.get(str(x["id"]),{}).get("name"))=="new" for x in wf["relationships"]["stages"]["data"]):
            continue
        dept=norm(job.get("department"))
        if dept not in cache:
            try:
                _,links=catalog(client,folder,[job])
                cache[dept]=links[dept]
            except Stop:
                reasons["department catalog unavailable"] += 1
                continue
        loc=norm(job.get("location"))
        city=norm(job.get("locationCity"))
        country=norm(job.get("locationCountry"))
        options=[i for i,v in cache[dept].items() if loc and loc in [norm(part) for part in v.split(" / ")]]
        if not options and city and country:
            options=[i for i,v in cache[dept].items() if any(norm(part) in {country+" - "+city,city+" - "+country,country+", "+city,city+", "+country} for part in v.split(" / "))]
        if len(options)!=1:
            reasons["location missing or ambiguous"] += 1
            continue
        req=str(job["requisitionId"])
        body={"data":{"type":"jobs","attributes":{"title":"TEST - MIGRATION - "+title,"status":"open","visibility":"private_job","description":desc,"employment_type":employment,"external_key_responsibilities_header":"Key responsibilities","key_responsibilities":job.get("keyResponsibilities") or desc,"selected_hiring_workflow_id":str(wf["id"]),"ask_for_address":True},"relationships":{"structure_link":rel("structure_links",options[0])}}}
        plan.append((req,body,grouped[key][:3]))
        if len(plan)==3:
            break
    print("Preflight exclusions:", dict(reasons))
    if len(plan)!=3:
        raise Stop("Preflight: fewer than three jobs with complete data and exact mappings. No writes.")
    for req,body,apps in plan:
        print(req,body["data"]["attributes"]["title"],"3 candidates")
    if not args.apply:
        print("Read only: 3 jobs / 9 applications")
        return
    with sqlite3.connect(folder/"ledger.sqlite") as db:
        db.execute("CREATE TABLE IF NOT EXISTS writes(marker TEXT PRIMARY KEY,digest TEXT,remote TEXT)")
        for req,body,apps in plan:
            marker="job-"+req
            title=body["data"]["attributes"]["title"]
            if not db.execute("SELECT 1 FROM writes WHERE marker=?",(marker,)).fetchone():
                existing=client.rows("jobs",**{"filter[search]":title,"filter[visibility]":"private_job","filter[status]":"open"})
                if any(x["attributes"].get("title")==title for x in existing):
                    raise Stop("Existing test job: "+req)
            jid=submit(client,db,marker,body)
            response=client.request("jobs/"+jid+"?include=stages")
            job=response["data"]
            if job["attributes"].get("status")!="open" or job["attributes"].get("visibility")!="private_job" or job["attributes"].get("title")!=title:
                raise Stop("Job status or visibility not verified")
            ids={str(x["id"]) for x in job.get("relationships",{}).get("stages",{}).get("data",[])}
            new=[str(x["id"]) for x in response.get("included",[]) if x["type"]=="stages" and str(x["id"]) in ids and norm(x["attributes"].get("name"))=="new"]
            if len(new)!=1:
                raise Stop("Job-specific New stage not verified: "+jid)
            for aid,attrs in apps:
                payload={"data":{"type":"applications","attributes":attrs,"relationships":{"job":rel("jobs",jid),"stage":rel("stages",new[0])}}}
                remote=submit(client,db,"app-"+req+"-"+aid,payload)
                print("Created application",remote)
    print("Completed 3 jobs / 9 applications")

if __name__=="__main__":
    try:
        main()
    except Stop as exc:
        raise SystemExit(str(exc))
