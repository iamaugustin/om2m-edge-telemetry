#!/usr/bin/env python3
"""Regenerate OM2M experimental charts from the formal batch ZIP. Requires matplotlib."""
from pathlib import Path
from collections import defaultdict, Counter
import argparse, csv, io, math, statistics as stats, zipfile
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

STRATEGIES = ("full","periodic","hybrid")
LABELS = {"full":"Full","periodic":"Periodic","hybrid":"Hybrid"}
COLORS = {"full":"#66788a","periodic":"#4d80a8","hybrid":"#14857b"}
SIZES = (5,10,15)

def read_csv(z, name):
    return list(csv.DictReader(io.StringIO(z.read(name).decode("utf-8"))))
def quantile(v, q):
    return sorted(v)[max(0,math.ceil(q*len(v))-1)] if v else None

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip",type=Path)
    parser.add_argument("--output",type=Path,default=Path("analysis_output"))
    a=parser.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    plt.rcParams.update({"font.family":"DejaVu Sans","font.size":12,"axes.spines.top":False,"axes.spines.right":False,
                         "axes.titleweight":"bold","figure.facecolor":"white","axes.facecolor":"white","savefig.dpi":180})
    z=zipfile.ZipFile(a.zip)
    listing=[x for x in z.namelist() if x.endswith("/all_trials.csv")]
    if len(listing)!=1:raise ValueError("Expected one formal batch all_trials.csv")
    prefix=listing[0].rsplit("/",1)[0]+"/"
    rows=read_csv(z,listing[0]);groups=defaultdict(list)
    for row in rows:groups[int(row["devices"]),row["strategy"]].append(row)
    summary=[]; grouped={}
    for n in SIZES:
      for strategy in STRATEGIES:
        rs=groups[n,strategy]
        assert len(rs)==3
        sumv=lambda k:sum(float(x[k]) for x in rs)
        avg=lambda k:sumv(k)/len(rs)
        vals=[]
        for r in rs:
            base=prefix+r["metrics_path"].rsplit("/",1)[0]
            events=read_csv(z,base+"/events.csv")
            notifications=read_csv(z,base+"/notifications.csv")
            reports=read_csv(z,base+"/reports.csv")
            raw=read_csv(z,base+"/raw_writes.csv")
            assert len(raw)==len(notifications)==int(r["expected_samples"])
            assert sum(x["ok"]=="True" for x in raw)==int(r["raw_writes_ok"])
            assert sum(x["received"]=="True" for x in notifications)==int(r["unique_notifications"])
            assert sum(x["ok"]=="True" for x in reports)==int(r["report_writes_ok"])
            assert sum(x["detected"]=="True" for x in events)==int(r["detected_events"])
            vals.extend(float(x["latency_s"]) for x in events if x["detected"]=="True")
        result=dict(devices=n,strategy=strategy,repeats=len(rs),pass_runs=sum(x["status"]=="pass" for x in rs),
                    samples=int(sumv("expected_samples")),raw_writes_ok=int(sumv("raw_writes_ok")),
                    notifications=int(sumv("unique_notifications")),notification_pct=100*sumv("unique_notifications")/sumv("expected_samples"),
                    late_for_summary=int(sumv("late_for_summary")),
                    summary_eligible_pct=(100*(sumv("unique_notifications")-sumv("late_for_summary"))/sumv("expected_samples") if strategy!="full" else None),
                    expected_reports_mean=avg("expected_reports"),reports_mean=avg("report_writes_ok"),
                    reports_min=min(int(x["report_writes_ok"]) for x in rs),reports_max=max(int(x["report_writes_ok"]) for x in rs),
                    body_bytes_mean=avg("report_body_bytes_ok"),body_bytes_min=min(int(x["report_body_bytes_ok"]) for x in rs),
                    body_bytes_max=max(int(x["report_body_bytes_ok"]) for x in rs),
                    events_expected=int(sumv("expected_events")),events_detected=int(sumv("detected_events")),
                    event_pct=100*sumv("detected_events")/sumv("expected_events"),
                    event_p95_s=quantile(vals,.95),event_p99_s=quantile(vals,.99),event_max_s=max(vals))
        for c in ("in_cse_process","mn_cse_container","simulator_edge_process"):
            for measure in ("cpu_mean_pct","memory_mean_mib"):
                k=f"{c}_{measure}"
                result[k]=avg(k)
                result[k+"_min"]=min(float(x[k]) for x in rs)
                result[k+"_max"]=max(float(x[k]) for x in rs)
        summary.append(result);grouped[n,strategy]=result
    with (a.output/"group_summary.csv").open("w",newline="",encoding="utf-8") as f:
        w=csv.DictWriter(f,fieldnames=list(summary[0]));w.writeheader();w.writerows(summary)
    def bars(ax,key,ylabel,title,scale=1,errors=False,log=False):
        centers=np.arange(3);width=.24
        for j,s in enumerate(STRATEGIES):
            v=np.array([grouped[n,s][key]/scale for n in SIZES])
            kw={}
            if errors:
                lo=np.array([grouped[n,s][key+"_min"]/scale for n in SIZES])
                hi=np.array([grouped[n,s][key+"_max"]/scale for n in SIZES])
                kw["yerr"]=[v-lo,hi-v];kw["capsize"]=3
            ax.bar(centers+(j-1)*width,v,width,color=COLORS[s],label=LABELS[s],**kw)
        ax.set_xticks(centers,SIZES);ax.set_xlabel("Simulated devices")
        ax.set_ylabel(ylabel);ax.set_title(title,loc="left",fontsize=14)
        ax.grid(axis="y",alpha=.23);ax.set_axisbelow(True)
        if log:ax.set_yscale("log")
    def finish(fig,path,caption,title):
        fig.suptitle(title,fontsize=19,fontweight="bold",x=.04,ha="left",y=.98)
        handles,labels=fig.axes[0].get_legend_handles_labels()
        if handles:fig.legend(handles,labels,loc="upper right",ncol=3,bbox_to_anchor=(.98,.927),frameon=False)
        fig.text(.04,.025,caption,fontsize=10,color="#475569")
        fig.tight_layout(rect=(.02,.065,.98,.87))
        fig.savefig(a.output/path,bbox_inches="tight",pad_inches=.18)
        plt.close(fig)
    fig,axs=plt.subplots(1,2,figsize=(12.5,5.5))
    bars(axs[0],"reports_mean","Successful CIN creations / run","A. IN-CSE write count")
    bars(axs[1],"body_bytes_mean","HTTP request body (KiB / run)","B. Payload volume",scale=1024)
    finish(fig,"01_central_load.png","Three runs per condition; means. 15-device results include missing notifications, so their reductions are not purely mechanism effects.","Central reporting burden")
    fig,axs=plt.subplots(1,2,figsize=(12.5,5.5))
    bars(axs[0],"event_p95_s","Seconds (log scale)","A. Event latency p95",log=True)
    bars(axs[1],"event_p99_s","Seconds (log scale)","B. Event latency p99",log=True)
    for ax in axs:ax.set_ylim(.015,15)
    finish(fig,"02_event_latency.png","Nearest-rank percentiles pooled across detected events in three runs. Missed events excluded; detection coverage is reported separately.","Abnormal-event reporting latency")
    fig,axs=plt.subplots(1,2,figsize=(12.5,5.5))
    for ax,key,title in [(axs[0],"notification_pct","A. Raw notification reception"),(axs[1],"event_pct","B. Event detection coverage")]:
        for s in STRATEGIES:
            v=[grouped[n,s][key] for n in SIZES]
            ax.plot(SIZES,v,"o-",color=COLORS[s],label=LABELS[s],linewidth=2.4,markersize=6)
            # labels at 15-device points, with enough spacing
            yoffset=8 if s=="hybrid" else -14 if s=="full" else 6
            ax.annotate(f"{v[-1]:.1f}%",(15,v[-1]),xytext=(7,yoffset),textcoords="offset points",color=COLORS[s],fontsize=11)
        ax.set_xlim(4,17);ax.set_ylim(72,103);ax.set_xticks(SIZES);ax.set_xlabel("Simulated devices");ax.set_ylabel("Percent")
        ax.set_title(title,loc="left",fontsize=14);ax.grid(alpha=.24)
    finish(fig,"03_reliability.png","Pooled numerator and denominator from three trials; all raw writes succeeded. A timeout or missing callback is not counted as a detected event.","Reliability degrades at larger workload")
    components=[("in_cse_process","IN-CSE JVM"),("mn_cse_container","MN-CSE container"),("simulator_edge_process","Simulator + Edge AE")]
    for metric,unit,filename,title,caption in [
       ("cpu_mean_pct","CPU utilization (%)","04_cpu_cost.png","Measured CPU by component","Mean of three run means; vertical bars span min–max run means. CPU shown as percent of one logical core; Docker and process scopes differ."),
       ("memory_mean_mib","Memory (MiB)","05_memory_cost.png","Measured memory by component","Run-mean memory, averaged across three trials. JVM/Python RSS and Docker memory usage are different scopes; do not sum or compare them directly.")]:
        fig,axs=plt.subplots(1,3,figsize=(14.5,5.5))
        for ax,(key,label) in zip(axs,components):
            bars(ax,f"{key}_{metric}",unit,label,errors=True)
        finish(fig,filename,caption,title)
    # One specific stress case, all devices share a 30-s missing-callback interval.
    case=next(x for x in rows if x["trial"]=="020_15dev_r1_periodic")
    base=prefix+case["metrics_path"].rsplit("/",1)[0]
    no=read_csv(z,base+"/notifications.csv")
    counts=Counter(int(x["sequence"]) for x in no if x["received"]=="True")
    fig,ax=plt.subplots(figsize=(12.5,4.8))
    xs=range(180)
    ax.step(xs,[counts[i] for i in xs],where="post",color="#14857b",linewidth=2)
    ax.axhline(15,color="#66788a",linestyle="--",label="Expected per sample index (15)")
    ax.axvspan(117,147,color="#c65c43",alpha=.15)
    ax.annotate("30 consecutive sample indices\nwith zero callbacks (117–146)",xy=(132,.4),xytext=(132,7),
                ha="center",arrowprops={"arrowstyle":"->","color":"#c65c43"},color="#9b3e2c",fontsize=12,fontweight="bold")
    ax.set_xlim(0,179);ax.set_ylim(-.6,16.5);ax.set_xlabel("Sample sequence (one index per second)")
    ax.set_ylabel("Notifications received (of 15)");ax.grid(alpha=.22);ax.set_title("15 devices · Periodic · Repetition 1",loc="left",fontsize=16)
    ax.legend(frameon=False,loc="lower left");fig.text(.08,.02,"Raw writes: 2,700/2,700 · callbacks: 2,245/2,700. Root cause not established.",fontsize=10,color="#475569")
    fig.tight_layout(rect=(0,.065,1,1));fig.savefig(a.output/"06_notification_gap.png",bbox_inches="tight",pad_inches=.15);plt.close(fig)
if __name__=="__main__":main()
