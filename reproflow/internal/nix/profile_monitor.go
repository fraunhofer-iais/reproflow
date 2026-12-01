package nix

import (
	"bufio"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"time"
)

type CmdProfile struct {
	PeakRSSBytes       int64
	PeakCPUPercent     float64
	PeakGPUUtilPercent *float64
	PeakGPUMemoryBytes *int64
}

type cmdProfileMonitor struct {
	done    chan struct{}
	wg      sync.WaitGroup
	mu      sync.Mutex
	profile CmdProfile
}

func startCmdProfileMonitor(rootPID int) *cmdProfileMonitor {
	m := &cmdProfileMonitor{done: make(chan struct{})}
	m.wg.Add(1)
	go func() {
		defer m.wg.Done()
		clkTck := linuxClockTicksPerSecond()
		pageSize := int64(os.Getpagesize())
		numCPU := runtime.NumCPU()
		prevCPU := int64(0)
		prevAt := time.Now()
		havePrev := false
		ticker := time.NewTicker(250 * time.Millisecond)
		defer ticker.Stop()

		for {
			select {
			case <-m.done:
				m.sample(rootPID, clkTck, pageSize, numCPU, &prevCPU, &prevAt, &havePrev)
				return
			case <-ticker.C:
				m.sample(rootPID, clkTck, pageSize, numCPU, &prevCPU, &prevAt, &havePrev)
			}
		}
	}()
	return m
}

func (m *cmdProfileMonitor) Stop() *CmdProfile {
	close(m.done)
	m.wg.Wait()
	m.mu.Lock()
	defer m.mu.Unlock()
	profile := m.profile
	return &profile
}

func (m *cmdProfileMonitor) sample(rootPID int, clkTck int64, pageSize int64, numCPU int, prevCPU *int64, prevAt *time.Time, havePrev *bool) {
	rssBytes, cpuTicks := sampleProcessTree(rootPID, pageSize)
	gpuUtil, gpuMem, gpuOK := sampleNvidiaSmi()
	now := time.Now()

	m.mu.Lock()
	defer m.mu.Unlock()
	if rssBytes > m.profile.PeakRSSBytes {
		m.profile.PeakRSSBytes = rssBytes
	}
	if *havePrev {
		elapsed := now.Sub(*prevAt).Seconds()
		if elapsed > 0 && clkTck > 0 {
			cpuPercent := (float64(cpuTicks-*prevCPU) / float64(clkTck)) / elapsed * 100.0
			if numCPU > 0 {
				cpuPercent = cpuPercent / float64(numCPU)
			}
			if cpuPercent > m.profile.PeakCPUPercent {
				m.profile.PeakCPUPercent = cpuPercent
			}
		}
	}
	*prevCPU = cpuTicks
	*prevAt = now
	*havePrev = true

	if gpuOK {
		if m.profile.PeakGPUUtilPercent == nil || gpuUtil > *m.profile.PeakGPUUtilPercent {
			value := gpuUtil
			m.profile.PeakGPUUtilPercent = &value
		}
		if m.profile.PeakGPUMemoryBytes == nil || gpuMem > *m.profile.PeakGPUMemoryBytes {
			value := gpuMem
			m.profile.PeakGPUMemoryBytes = &value
		}
	}
}

func linuxClockTicksPerSecond() int64 {
	out, err := exec.Command("getconf", "CLK_TCK").Output()
	if err != nil {
		return 100
	}
	value, err := strconv.ParseInt(strings.TrimSpace(string(out)), 10, 64)
	if err != nil || value <= 0 {
		return 100
	}
	return value
}

func sampleProcessTree(rootPID int, pageSize int64) (int64, int64) {
	entries, err := os.ReadDir("/proc")
	if err != nil {
		return 0, 0
	}

	stats := map[int]procSnapshot{}
	children := map[int][]int{}
	for _, entry := range entries {
		if !entry.IsDir() {
			continue
		}
		pid, err := strconv.Atoi(entry.Name())
		if err != nil {
			continue
		}
		snapshot, ok := readProcSnapshot(pid, pageSize)
		if !ok {
			continue
		}
		stats[pid] = snapshot
		children[snapshot.PPID] = append(children[snapshot.PPID], pid)
	}

	stack := []int{rootPID}
	seen := map[int]bool{}
	var rssBytes int64
	var cpuTicks int64
	for len(stack) > 0 {
		pid := stack[len(stack)-1]
		stack = stack[:len(stack)-1]
		if seen[pid] {
			continue
		}
		seen[pid] = true
		if snapshot, ok := stats[pid]; ok {
			rssBytes += snapshot.RSSBytes
			cpuTicks += snapshot.CPUTicks
		}
		stack = append(stack, children[pid]...)
	}
	return rssBytes, cpuTicks
}

type procSnapshot struct {
	PPID     int
	RSSBytes int64
	CPUTicks int64
}

func readProcSnapshot(pid int, pageSize int64) (procSnapshot, bool) {
	statPath := filepath.Join("/proc", strconv.Itoa(pid), "stat")
	raw, err := os.ReadFile(statPath)
	if err != nil {
		return procSnapshot{}, false
	}
	line := strings.TrimSpace(string(raw))
	closeIdx := strings.LastIndex(line, ")")
	if closeIdx == -1 || closeIdx+2 >= len(line) {
		return procSnapshot{}, false
	}
	fields := strings.Fields(line[closeIdx+2:])
	if len(fields) < 22 {
		return procSnapshot{}, false
	}

	ppid, err := strconv.Atoi(fields[1])
	if err != nil {
		return procSnapshot{}, false
	}
	utime, err := strconv.ParseInt(fields[11], 10, 64)
	if err != nil {
		return procSnapshot{}, false
	}
	stime, err := strconv.ParseInt(fields[12], 10, 64)
	if err != nil {
		return procSnapshot{}, false
	}
	rssPages, err := strconv.ParseInt(fields[21], 10, 64)
	if err != nil {
		return procSnapshot{}, false
	}
	return procSnapshot{
		PPID:     ppid,
		RSSBytes: rssPages * pageSize,
		CPUTicks: utime + stime,
	}, true
}

func sampleNvidiaSmi() (float64, int64, bool) {
	if _, err := exec.LookPath("nvidia-smi"); err != nil {
		return 0, 0, false
	}
	args := []string{"--query-gpu=utilization.gpu,memory.used", "--format=csv,noheader,nounits"}
	if visible := visibleGPUSelection(); visible != "" {
		args = append([]string{"--id=" + visible}, args...)
	}
	cmd := exec.Command("nvidia-smi", args...)
	out, err := cmd.Output()
	if err != nil {
		return 0, 0, false
	}

	var maxUtil float64
	var maxMemMB int64
	scanner := bufio.NewScanner(strings.NewReader(string(out)))
	found := false
	for scanner.Scan() {
		line := strings.TrimSpace(scanner.Text())
		if line == "" {
			continue
		}
		parts := strings.Split(line, ",")
		if len(parts) < 2 {
			continue
		}
		util, err1 := strconv.ParseFloat(strings.TrimSpace(parts[0]), 64)
		memMB, err2 := strconv.ParseInt(strings.TrimSpace(parts[1]), 10, 64)
		if err1 != nil || err2 != nil {
			continue
		}
		found = true
		if util > maxUtil {
			maxUtil = util
		}
		if memMB > maxMemMB {
			maxMemMB = memMB
		}
	}
	if !found {
		return 0, 0, false
	}
	return maxUtil, maxMemMB * 1024 * 1024, true
}

func visibleGPUSelection() string {
	raw := strings.TrimSpace(os.Getenv("CUDA_VISIBLE_DEVICES"))
	if raw == "" {
		return ""
	}
	parts := strings.Split(raw, ",")
	ids := make([]string, 0, len(parts))
	for _, part := range parts {
		part = strings.TrimSpace(part)
		if part == "" {
			continue
		}
		if _, err := strconv.Atoi(part); err != nil {
			return ""
		}
		ids = append(ids, part)
	}
	if len(ids) == 0 {
		return ""
	}
	return strings.Join(ids, ",")
}
