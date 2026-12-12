"""Bounded, read-only Linux/NVIDIA observations. Never infer server ownership."""
import csv
import io
import math
import subprocess
from pathlib import Path
import requests
from django.conf import settings
from django.utils import timezone


def number(value):
    try:
        result=float(value)
        return result if math.isfinite(result) else None
    except (ValueError,TypeError):return None


def command(args):
    try:
        result=subprocess.run(args,capture_output=True,text=True,timeout=2,check=False)
        if result.returncode:raise RuntimeError(result.stderr.strip()[:250] or result.stdout.strip()[:250])
        return result.stdout[:16384]
    except (OSError,subprocess.TimeoutExpired,RuntimeError) as exc:
        raise RuntimeError(str(exc)) from exc


def sample(previous=None):
    previous=previous or {};out={'observed_at':timezone.now().isoformat(),'sources':{},'errors':{},
        'gpu_temp_c':None,'gpu_util_percent':None,'vram_used_mb':None,'vram_total_mb':None,
        'gpu_power_w':None,'cpu_temp_c':None,'cpu_percent':None,'ram_percent':None,
        'loaded_models':None,'model_activity':'Per-client active inference/loading is not exposed by /api/ps.',
        'exclusive_model_ownership':'unproven; shared Ollama service','gpu_processes':None}
    try:
        text=command(['nvidia-smi','--query-gpu=index,name,temperature.gpu,utilization.gpu,memory.used,memory.total,power.draw','--format=csv,noheader,nounits'])
        rows=list(csv.reader(io.StringIO(text)))
        row=next(r for r in rows if r[0].strip()=='0')
        out.update(gpu_name=row[1].strip(),gpu_temp_c=number(row[2]),gpu_util_percent=number(row[3]),
            vram_used_mb=number(row[4]),vram_total_mb=number(row[5]),gpu_power_w=number(row[6]))
        out['sources']['gpu']='nvidia-smi device 0 (measured)'
    except (RuntimeError,StopIteration,IndexError) as exc:out['errors']['gpu']=str(exc)
    try:
        rows=csv.reader(io.StringIO(command(['nvidia-smi','--query-compute-apps=pid,process_name,used_gpu_memory','--format=csv,noheader,nounits'])))
        out['gpu_processes']=[{'pid':r[0].strip(),'name':r[1].strip(),'vram_mb':number(r[2])} for r in rows if len(r)>=3]
    except RuntimeError as exc:out['errors']['gpu_processes']=str(exc)
    try:
        readings=[]
        for path in Path('/sys/class/hwmon').glob('hwmon*/name'):
            if path.read_text().strip() in {'coretemp','k10temp','zenpower','cpu_thermal'}:
                for sensor in path.parent.glob('temp*_input'):
                    value=number(sensor.read_text().strip())
                    if value is not None and -10<value/1000<150:readings.append(value/1000)
        if readings:out['cpu_temp_c']=max(readings);out['sources']['cpu_temp']='Identified CPU hwmon driver, maximum measured channel'
        else:out['errors']['cpu_temp']='No identified CPU temperature sensor available.'
    except OSError as exc:out['errors']['cpu_temp']=str(exc)
    try:
        cpu=[int(x) for x in Path('/proc/stat').read_text().splitlines()[0].split()[1:9]]
        counters={'total':sum(cpu),'idle':cpu[3]+cpu[4]}
        old=previous.get('_cpu_counters',{});delta=counters['total']-old.get('total',counters['total'])
        if delta>0:out['cpu_percent']=round(100*(1-(counters['idle']-old.get('idle',counters['idle']))/delta),2)
        out['_cpu_counters']=counters;out['sources']['cpu_util']='Measured /proc/stat counter delta; unavailable before a second sample'
        mem={line.split(':')[0]:int(line.split()[1]) for line in Path('/proc/meminfo').read_text().splitlines()}
        out['ram_percent']=round(100*(1-mem['MemAvailable']/mem['MemTotal']),2)
        out['ram_total_mb']=round(mem['MemTotal']/1024);out['sources']['ram']='Measured /proc/meminfo MemAvailable / MemTotal'
    except (OSError,ValueError,KeyError,IndexError) as exc:out['errors']['proc']=str(exc)
    try:
        result=requests.get(settings.OLLAMA_URL+'/api/ps',timeout=1.5);result.raise_for_status()
        out['loaded_models']=result.json()['models'];out['sources']['models']='Ollama /api/ps: loaded models, not active-client ownership'
    except (requests.RequestException,ValueError,KeyError) as exc:out['errors']['ollama']=str(exc)
    return out
