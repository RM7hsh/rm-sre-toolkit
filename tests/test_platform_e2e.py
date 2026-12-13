#!/usr/bin/env python3
"""End-to-end platform health, HTTP/2 coalescing, API CRUD, and RBAC test suite."""
import base64
import html
import http.cookiejar
import json
import os
import re
import ssl
import subprocess
import unittest
import urllib.error
import urllib.parse
import urllib.request

ROOT_DIR = os.path.expanduser("~/rm-cloud-platform")
CA_FILE = os.path.join(ROOT_DIR, "secrets/pki/rm-cloud-root-ca.crt")
SSL_CTX = ssl.create_default_context(cafile=CA_FILE)


def load_env(path):
    res = {}
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            res[k.strip()] = v.strip()
    return res


CREDS = load_env(os.path.join(ROOT_DIR, "secrets/platform_creds.env"))
OIDC = load_env(os.path.join(ROOT_DIR, "secrets/oidc.env"))
GITEA = load_env(os.path.join(ROOT_DIR, "secrets/gitea.env"))


def req(url, method="GET", data=None, headers=None, opener=None, allow_codes=(200,)):
    headers = headers or {}
    if isinstance(data, dict):
        data = urllib.parse.urlencode(data).encode()
    elif isinstance(data, str):
        data = data.encode()
    r = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        resp = opener.open(r, timeout=15) if opener else urllib.request.urlopen(r, timeout=15, context=SSL_CTX)
        return resp.status, resp.geturl(), resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code in allow_codes:
            return e.code, url, e.read().decode("utf-8", "replace")
        raise


def keycloak_token(client_id, client_secret, username, password, realm="rm-cloud"):
    payload = {
        "client_id": client_id,
        "username": username,
        "password": password,
        "grant_type": "password",
        "scope": "openid profile email groups",
    }
    if client_secret:
        payload["client_secret"] = client_secret
    st, _, body = req(f"https://auth.lab.rm.se/realms/{realm}/protocol/openid-connect/token", method="POST", data=payload)
    assert st == 200
    return json.loads(body)


def basic_auth(u, p):
    return {"Authorization": "Basic " + base64.b64encode(f"{u}:{p}".encode()).decode()}


class PlatformE2ETests(unittest.TestCase):
    def test_01_endpoints_and_no_503(self):
        for host, path, expected in [
            ("wiki.lab.rm.se", "/", (200, 302)),
            ("auth.lab.rm.se", "/realms/rm-cloud/.well-known/openid-configuration", (200,)),
            ("argocd.lab.rm.se", "/", (200,)),
            ("grafana.lab.rm.se", "/api/health", (200,)),
            ("git.lab.rm.se", "/api/v1/version", (200,)),
            ("api.lab.rm.se", "/readyz", (200,)),
            ("vm.lab.rm.se", "/health", (200,)),
            ("vlogs.lab.rm.se", "/health", (200,)),
            ("tempo.lab.rm.se", "/ready", (200,)),
            ("tempo.lab.rm.se", "/", (200, 302)),
            ("ca.lab.rm.se", "/", (200,)),
            ("ca.lab.rm.se", "/rm-cloud-root-ca.crt", (200,)),
            ("ca.lab.rm.se", "/rm-cloud-root-ca.cer", (200,)),
            ("ca.lab.rm.se", "/install-linux.sh", (200,)),
            ("podinfo.lab.rm.se", "/api/info", (200,)),
            ("hubble.lab.rm.se", "/", (200,)),
            ("vault.lab.rm.se", "/v1/sys/health", (200,)),
            ("nora.lab.rm.se", "/", (200, 303)),
            ("hub.lab.rm.se", "/status.php", (200,)),
        ]:
            st, _, _ = req(f"https://{host}{path}", allow_codes=expected)
            self.assertIn(st, expected, f"{host}{path} returned unexpected HTTP {st}")

    def test_02_http2_coalescing_fix(self):
        # Verify HTTP/2 request hitting core_https_fe (grafana cert) with K8s Host header does not return 503
        for host in ("auth.lab.rm.se", "argocd.lab.rm.se"):
            out = subprocess.check_output(
                ["curl", "-sk", "--http2", "--cacert", CA_FILE, "--resolve", "grafana.lab.rm.se:443:192.168.77.235",
                 "-H", f"Host: {host}", "-o", "/dev/null", "-w", "%{http_code}", "https://grafana.lab.rm.se/"],
                text=True,
            ).strip()
            self.assertIn(out, ("200", "302"), f"HTTP/2 coalesced {host} returned {out}")

    def test_03_telemetry_api_crud_and_validation(self):
        st, _, _ = req("https://api.lab.rm.se/api/v1/events", method="POST", data="{}", headers={"Content-Type": "application/json"}, allow_codes=(400,))
        self.assertEqual(st, 400)
        payload = json.dumps({"device_id": "e2e-test-01", "event_type": "e2e", "payload": "ok"})
        st, _, body = req("https://api.lab.rm.se/api/v1/events", method="POST", data=payload, headers={"Content-Type": "application/json"}, allow_codes=(201,))
        self.assertEqual(st, 201)
        self.assertIn("e2e-test-01", body)
        st, _, gbody = req("https://api.lab.rm.se/api/v1/events")
        self.assertEqual(st, 200)
        self.assertIn("e2e-test-01", gbody)

    def test_04_observability_dashboards_and_targets(self):
        _, _, body = req("https://grafana.lab.rm.se/api/search?type=dash-db", headers=basic_auth("admin", CREDS["GRAFANA_ADMIN_PASSWORD"]))
        uids = {d["uid"] for d in json.loads(body)}
        for required in ("rm-cloud-overview", "rm-cloud-memory", "rm-cloud-haproxy", "rm-cloud-cadvisor"):
            self.assertIn(required, uids, f"Missing dashboard {required}")
        _, _, down_check = req("http://192.168.77.239:8429/targets")
        self.assertNotIn("state=down", down_check, "Found DOWN target in vmagent")
        for promql in (
            'count(container_memory_rss{name!="",pod=""})',
            'count(container_memory_working_set_bytes{container!="",container!="POD"})',
            'count(kube_pod_status_phase{phase="Running"}==1)',
        ):
            qurl = "http://192.168.77.239:8428/api/v1/query?query=" + urllib.parse.quote(promql)
            _, _, res = req(qurl)
            val = float(json.loads(res)["data"]["result"][0]["value"][1])
            self.assertGreater(val, 0, f"Empty metric for {promql}")
        req("https://podinfo.lab.rm.se/")
        _, _, svc_tags = req("https://tempo.lab.rm.se/api/search/tag/service.name/values")
        self.assertIn("podinfo", json.loads(svc_tags).get("tagValues", []), "Expected podinfo service in Tempo")
        _, _, tempo_search = req("https://tempo.lab.rm.se/api/search?limit=5")
        self.assertGreater(len(json.loads(tempo_search).get("traces", [])), 0, "Expected traces in Tempo")

    def test_05_rbac_tiers_across_keycloak_gitea_argocd(self):
        # 1. Keycloak groups claim verification
        for user, pw, expected_grp in [
            (CREDS["RM_ENG_USER"], CREDS["RM_ENG_PASSWORD"], "engineers"),
            (CREDS["RM_DEV_USER"], CREDS["RM_DEV_PASSWORD"], "developers"),
            (CREDS["RM_PM_USER"], CREDS["RM_PM_PASSWORD"], "pm"),
            (CREDS["RM_JR_USER"], CREDS["RM_JR_PASSWORD"], "juniors"),
        ]:
            tok = keycloak_token("grafana", OIDC["GRAFANA_OIDC_SECRET"], user, pw)
            _, _, ui = req("https://auth.lab.rm.se/realms/rm-cloud/protocol/openid-connect/userinfo",
                           headers={"Authorization": f"Bearer {tok['access_token']}"})
            self.assertIn(expected_grp, json.loads(ui).get("groups", []))

        # 2. Gitea org permissions & branch protection
        # rm-jr must NOT have write on app-dev/rm-telemetry-service or read private platform-ops if restricted
        st, _, _ = req("https://git.lab.rm.se/api/v1/repos/app-dev/rm-telemetry-service", headers=basic_auth(CREDS["RM_JR_USER"], CREDS["RM_JR_PASSWORD"]), allow_codes=(200, 404))
        if st == 200:
            _, _, repo_meta = req("https://git.lab.rm.se/api/v1/repos/app-dev/rm-telemetry-service", headers=basic_auth(CREDS["RM_JR_USER"], CREDS["RM_JR_PASSWORD"]))
            self.assertFalse(json.loads(repo_meta)["permissions"]["push"], "Junior should NOT have push permission on app-dev")
        # main branch protection check
        _, _, bp = req("https://git.lab.rm.se/api/v1/repos/app-dev/rm-telemetry-service/branch_protections", headers=basic_auth(GITEA["GITEA_USER"], GITEA["GITEA_PASSWORD"]))
        prot = json.loads(bp)
        self.assertTrue(len(prot) >= 1 and not prot[0]["enable_push"], "app-dev main branch must block direct push")

        # 2b. Granular corporate RBAC: monitoring-ops (rm-dev write, rm-jr read), ansible-core-roles (rm-dev read-only)
        _, _, mon_dev = req("https://git.lab.rm.se/api/v1/repos/monitoring-ops/infra-monitoring", headers=basic_auth(CREDS["RM_DEV_USER"], CREDS["RM_DEV_PASSWORD"]))
        self.assertTrue(json.loads(mon_dev)["permissions"]["push"])
        _, _, core_dev = req("https://git.lab.rm.se/api/v1/repos/platform-ops/ansible-core-roles", headers=basic_auth(CREDS["RM_DEV_USER"], CREDS["RM_DEV_PASSWORD"]))
        self.assertTrue(json.loads(core_dev)["permissions"]["pull"])
        self.assertFalse(json.loads(core_dev)["permissions"]["push"])
        st_hidden, _, _ = req("https://git.lab.rm.se/api/v1/repos/platform-ops/rm-infra-bootstrap", headers=basic_auth(CREDS["RM_DEV_USER"], CREDS["RM_DEV_PASSWORD"]), allow_codes=(404,))
        self.assertEqual(st_hidden, 404)
        _, _, mon_jr = req("https://git.lab.rm.se/api/v1/repos/monitoring-ops/infra-monitoring", headers=basic_auth(CREDS["RM_JR_USER"], CREDS["RM_JR_PASSWORD"]))
        self.assertFalse(json.loads(mon_jr)["permissions"]["push"])

        # 2c. Base container registry org RBAC (engineers=write, developers & juniors=read-only)
        _, _, base_eng = req("https://git.lab.rm.se/api/v1/repos/base/alpine", headers=basic_auth(CREDS["RM_ENG_USER"], CREDS["RM_ENG_PASSWORD"]))
        self.assertTrue(json.loads(base_eng)["permissions"]["push"])
        _, _, base_dev = req("https://git.lab.rm.se/api/v1/repos/base/alpine", headers=basic_auth(CREDS["RM_DEV_USER"], CREDS["RM_DEV_PASSWORD"]))
        self.assertTrue(json.loads(base_dev)["permissions"]["pull"])
        self.assertFalse(json.loads(base_dev)["permissions"]["push"])
        _, _, base_jr = req("https://git.lab.rm.se/api/v1/repos/base/alpine", headers=basic_auth(CREDS["RM_JR_USER"], CREDS["RM_JR_PASSWORD"]))
        self.assertFalse(json.loads(base_jr)["permissions"]["push"])

        # 3. ArgoCD OIDC RBAC: rm-eng can get apps; verify OIDC browser flow works for rm-dev & rm-jr & rm7
        for user, pw in [
            (CREDS["RM7_USER"], CREDS["RM7_PASSWORD"]),
            (CREDS["RM_ENG_USER"], CREDS["RM_ENG_PASSWORD"]),
            (CREDS["RM_DEV_USER"], CREDS["RM_DEV_PASSWORD"]),
            (CREDS["RM_JR_USER"], CREDS["RM_JR_PASSWORD"]),
        ]:
            cj = http.cookiejar.CookieJar()
            opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=SSL_CTX), urllib.request.HTTPCookieProcessor(cj))
            _, cur, page = req("https://argocd.lab.rm.se/auth/login", opener=opener)
            m = re.search(r'action="([^"]+)"', page)
            self.assertIsNotNone(m)
            _, fin, _ = req(html.unescape(m.group(1)), method="POST", data={"username": user, "password": pw, "credentialId": ""}, opener=opener)
            self.assertTrue(any(c.name == "argocd.token" for c in cj), f"ArgoCD OIDC cookie missing for {user} ({fin})")

    def test_06_nora_base_registry_velero_kyverno(self):
        st, _, nora_stats = req("http://192.168.77.237:4000/api/ui/stats")
        self.assertEqual(st, 200)
        self.assertGreaterEqual(json.loads(nora_stats).get("docker", 0), 1)
        st_acng, _, _ = req("http://192.168.77.237:3142/acng-report.html")
        self.assertEqual(st_acng, 200)

        _, _, pkgs_raw = req("https://git.lab.rm.se/api/v1/packages/base?limit=50", headers=basic_auth(GITEA["GITEA_USER"], GITEA["GITEA_PASSWORD"]))
        pkg_names = {p["name"] for p in json.loads(pkgs_raw) if p["type"] == "container"}
        for expected_img in ("alpine", "ubuntu", "nginx", "distroless-static", "golang", "python", "devsecops-runner"):
            self.assertIn(expected_img, pkg_names, f"Missing base/* container image: {expected_img}")

        kc = os.path.join(ROOT_DIR, "secrets/kubeconfig")
        vpol = subprocess.check_output(["kubectl", "--kubeconfig", kc, "get", "validatingpolicy", "require-internal-registry", "-o", "jsonpath={.status.conditionStatus.ready}"], text=True)
        # Validate policy exists and schedule/backups exist
        sched = subprocess.check_output(["kubectl", "--kubeconfig", kc, "-n", "velero", "get", "schedule", "rm-weekly-critical", "-o", "jsonpath={.spec.schedule}"], text=True).strip()
        self.assertEqual(sched, "0 3 * * 0")
        bkp = subprocess.check_output(["kubectl", "--kubeconfig", kc, "-n", "velero", "get", "backup.velero.io", "rm-baseline-verify", "-o", "jsonpath={.status.phase}"], text=True).strip()
        self.assertEqual(bkp, "Completed")

    def test_07_nextcloud_hub_talk_deck_and_alert_bridge(self):
        hdrs = basic_auth("admin", CREDS["NEXTCLOUD_ADMIN_PASSWORD"])
        hdrs["OCS-APIRequest"] = "true"
        hdrs["Accept"] = "application/json"
        st, _, rooms_raw = req("https://hub.lab.rm.se/ocs/v2.php/apps/spreed/api/v4/room", headers=hdrs)
        self.assertEqual(st, 200)
        rooms = {r["name"] for r in json.loads(rooms_raw)["ocs"]["data"]}
        for ch in ("infra-alerts", "ops-engineers", "dev-backend", "pm-projects"):
            self.assertIn(ch, rooms, f"Missing Talk channel {ch}")

        st_b, _, boards_raw = req("https://hub.lab.rm.se/index.php/apps/deck/api/v1.0/boards", headers=hdrs)
        self.assertEqual(st_b, 200)
        self.assertIn("RM Cloud Platform Operations", {b["title"] for b in json.loads(boards_raw)})

        st_wh, _, wh_body = req("http://192.168.77.192:8080/healthz")
        self.assertEqual(st_wh, 200)
        self.assertIn("ok", wh_body)


if __name__ == "__main__":
    unittest.main(verbosity=2)
