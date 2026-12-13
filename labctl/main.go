package main

import (
	"crypto/tls"
	"flag"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"time"
)

type endpoint struct {
	name string
	addr string
	kind string // "tcp" or "http"
}

var coreEndpoints = []endpoint{
	{"K8s API VIP", "192.168.77.232:6443", "tcp"},
	{"Edge Ingress VIP", "192.168.77.235:443", "tcp"},
	{"CoreDNS", "192.168.77.236:53", "tcp"},
	{"OpenBao", "http://192.168.77.236:8200/v1/sys/health?standbyok=true&sealedcode=200&uninitcode=200", "http"},
	{"NORA Cache", "http://192.168.77.237:4000/", "http"},
	{"Gitea", "http://192.168.77.238:3000/api/v1/version", "http"},
	{"VictoriaMetrics", "http://192.168.77.239:8428/health", "http"},
	{"VictoriaLogs", "http://192.168.77.239:9428/health", "http"},
	{"Grafana", "http://192.168.77.239:3000/api/health", "http"},
}

func main() {
	if len(os.Args) < 2 {
		printUsage()
		os.Exit(1)
	}

	switch os.Args[1] {
	case "health":
		runHealth()
	case "logs":
		runLogs(os.Args[2:])
	case "backup":
		runBackup(os.Args[2:])
	default:
		printUsage()
		os.Exit(1)
	}
}

func printUsage() {
	fmt.Println("labctl - RM Cloud Platform SRE CLI")
	fmt.Println("Commands:")
	fmt.Println("  health                       Check VIPs, CoreDNS, OpenBao, NORA, Gitea, VictoriaMetrics/Logs, Grafana")
	fmt.Println("  logs -q '* error' -limit 20  Query VictoriaLogs via LogsQL HTTP API")
	fmt.Println("  backup <name>                Trigger manual Velero cluster backup to Rook-Ceph S3")
}

func runHealth() {
	client := &http.Client{
		Timeout: 3 * time.Second,
		Transport: &http.Transport{
			TLSClientConfig: &tls.Config{InsecureSkipVerify: true},
		},
	}
	failed := false
	for _, ep := range coreEndpoints {
		if ep.kind == "tcp" {
			conn, err := net.DialTimeout("tcp", ep.addr, 2*time.Second)
			if err != nil {
				fmt.Printf("[FAIL] %-20s (%s): %v\n", ep.name, ep.addr, err)
				failed = true
			} else {
				_ = conn.Close()
				fmt.Printf("[ OK ] %-20s (%s)\n", ep.name, ep.addr)
			}
			continue
		}
		resp, err := client.Get(ep.addr)
		if err != nil {
			fmt.Printf("[FAIL] %-20s (%s): %v\n", ep.name, ep.addr, err)
			failed = true
			continue
		}
		_ = resp.Body.Close()
		if resp.StatusCode >= 500 {
			fmt.Printf("[FAIL] %-20s (%s): HTTP %d\n", ep.name, ep.addr, resp.StatusCode)
			failed = true
		} else {
			fmt.Printf("[ OK ] %-20s (%s): HTTP %d\n", ep.name, ep.addr, resp.StatusCode)
		}
	}
	if failed {
		os.Exit(1)
	}
}

func runLogs(args []string) {
	fs := flag.NewFlagSet("logs", flag.ExitOnError)
	query := fs.String("q", "*", "LogsQL query string")
	limit := fs.Int("limit", 20, "Max log lines")
	vlogsURL := fs.String("url", "http://192.168.77.239:9428", "VictoriaLogs base URL")
	_ = fs.Parse(args)

	u := fmt.Sprintf("%s/select/logsql/query?query=%s&limit=%d",
		*vlogsURL, url.QueryEscape(*query), *limit)
	resp, err := http.Get(u) //nolint:gosec
	if err != nil {
		fmt.Fprintf(os.Stderr, "VictoriaLogs query error: %v\n", err)
		os.Exit(1)
	}
	defer func() { _ = resp.Body.Close() }()
	_, _ = io.Copy(os.Stdout, resp.Body)
}

func runBackup(args []string) {
	name := fmt.Sprintf("manual-%s", time.Now().Format("20060102-150405"))
	if len(args) > 0 && args[0] != "" {
		name = args[0]
	}
	fmt.Printf("Triggering manual Velero backup '%s'...\n", name)
	cmd := exec.Command("velero", "backup", "create", name, "--wait")
	cmd.Stdout = os.Stdout
	cmd.Stderr = os.Stderr
	if err := cmd.Run(); err != nil {
		fmt.Fprintf(os.Stderr, "Backup failed: %v\n", err)
		os.Exit(1)
	}
}
