"""Alertmanager webhook that starts one Claude triage Job per batch of new alerts.

The Jobs are the only state: each one records the fingerprints of the alerts it
covers in an annotation, and the Job TTL is how long an alert counts as handled.
Only the standard library, so it runs on the stock python image.
"""

import json
import os
import ssl
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SA = "/var/run/secrets/kubernetes.io/serviceaccount"
NAMESPACE = open(f"{SA}/namespace").read().strip()
API = f"https://{os.environ['KUBERNETES_SERVICE_HOST']}:{os.environ['KUBERNETES_SERVICE_PORT']}"
JOBS_URL = f"{API}/apis/batch/v1/namespaces/{NAMESPACE}/jobs"
SSL = ssl.create_default_context(cafile=f"{SA}/ca.crt")

APP_LABEL = "app.kubernetes.io/name"
APP = "alert-triage-run"
FINGERPRINTS = "alert-triage/fingerprints"
IGNORED = {"Watchdog", "InfoInhibitor"}
MAX_ACTIVE = int(os.environ["MAX_ACTIVE"])
JOB_TTL = int(os.environ["JOB_TTL_SECONDS"])
PASSTHROUGH = ["CLAUDE_MODEL", "CLAUDE_VERSION", "FLUX_VERSION", "KUBECTL_VERSION", "TALOSCTL_VERSION"]

lock = threading.Lock()


def kube(method, url, body=None):
    token = open(f"{SA}/token").read().strip()
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body else None)
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, context=SSL, timeout=10) as resp:
        return json.load(resp)


def finished(job):
    return any(c["type"] in ("Complete", "Failed") and c["status"] == "True" for c in job.get("status", {}).get("conditions", []))


def job_manifest(alerts):
    names = sorted({a["labels"].get("alertname", "?") for a in alerts})
    env = [{"name": k, "value": os.environ[k]} for k in PASSTHROUGH]
    env += [
        {"name": "ALERTS", "value": json.dumps(alerts)},
        {"name": "ALERT_NAMES", "value": ", ".join(names)},
        {"name": "HOME", "value": "/tmp/home"},
        {"name": "JOB_NAME", "valueFrom": {"fieldRef": {"fieldPath": "metadata.labels['job-name']"}}},
        {"name": "NODE", "valueFrom": {"fieldRef": {"fieldPath": "status.hostIP"}}},
    ]
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "generateName": "alert-triage-",
            "labels": {APP_LABEL: APP},
            "annotations": {FINGERPRINTS: ",".join(a["fingerprint"] for a in alerts)},
        },
        "spec": {
            "activeDeadlineSeconds": 1200,
            "backoffLimit": 0,
            "ttlSecondsAfterFinished": JOB_TTL,
            "template": {
                "metadata": {"labels": {APP_LABEL: APP}},
                "spec": {
                    "serviceAccountName": "alert-triage-job",
                    "restartPolicy": "Never",
                    "securityContext": {"runAsNonRoot": True, "runAsUser": 1000, "runAsGroup": 1000},
                    "containers": [{
                        "name": "triage",
                        "image": os.environ["JOB_IMAGE"],
                        "command": ["bash", "/app/triage.sh"],
                        "env": env,
                        "envFrom": [{"secretRef": {"name": "alert-triage-secret"}}],
                        "securityContext": {
                            "allowPrivilegeEscalation": False,
                            "readOnlyRootFilesystem": True,
                            "capabilities": {"drop": ["ALL"]},
                        },
                        "resources": {"requests": {"cpu": "100m", "memory": "256Mi"}, "limits": {"memory": "1Gi"}},
                        "volumeMounts": [
                            {"name": "scripts", "mountPath": "/app", "readOnly": True},
                            {"name": "talos", "mountPath": "/var/run/secrets/talos.dev", "readOnly": True},
                            {"name": "tmp", "mountPath": "/tmp"},
                        ],
                    }],
                    "volumes": [
                        {"name": "scripts", "configMap": {"name": "alert-triage-configmap"}},
                        {"name": "talos", "secret": {"secretName": "alert-triage-job"}},
                        {"name": "tmp", "emptyDir": {}},
                    ],
                },
            },
        },
    }


def handle(payload):
    """Returns the HTTP status for Alertmanager; 503 makes it retry later."""
    alerts = [
        {k: a.get(k) for k in ("fingerprint", "labels", "annotations", "startsAt")}
        for a in payload.get("alerts", [])
        if a.get("status") == "firing" and a["labels"].get("alertname") not in IGNORED
    ]
    if not alerts:
        return 200
    with lock:
        jobs = kube("GET", f"{JOBS_URL}?labelSelector={APP_LABEL}%3D{APP}")["items"]
        seen = {fp for j in jobs for fp in j["metadata"].get("annotations", {}).get(FINGERPRINTS, "").split(",")}
        new = [a for a in alerts if a["fingerprint"] not in seen]
        if not new:
            return 200
        active = sum(1 for j in jobs if not finished(j))
        if active >= MAX_ACTIVE:
            print(f"{active} triage jobs running, deferring {len(new)} alert(s)", flush=True)
            return 503
        job = kube("POST", JOBS_URL, job_manifest(new))
        print(f"started {job['metadata']['name']} for {[a['labels'].get('alertname') for a in new]}", flush=True)
    return 200


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path == "/healthz" else 404)
        self.end_headers()

    def do_POST(self):
        try:
            payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            status = handle(payload)
        except (urllib.error.URLError, ValueError, KeyError) as e:
            print(f"error: {e}", flush=True)
            status = 500
        self.send_response(status)
        self.end_headers()

    def log_message(self, *args):
        pass


ThreadingHTTPServer(("", 8080), Handler).serve_forever()
