package main

import (
	"bufio"
	"bytes"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// Only Discord's default RTC connection counts, not screen sharing or the
// presence of a capture stream. Unknown state must not play a cue.
var voiceLine = regexp.MustCompile(`\[RTCConnection\([^,\n]+, default\)\] (?:RTC connection state: \S+ => (\S+)|Destroy RTCConnection)`)

type discordProcess struct {
	pid     string
	ticks   int64
	phoenix bool
}

func processIdentity(pid string) discordProcess {
	stat, err := os.ReadFile(filepath.Join("/proc", pid, "stat"))
	end := bytes.LastIndexByte(stat, ')')
	if err != nil || end < 0 {
		return discordProcess{}
	}
	fields := bytes.Fields(stat[end+1:])
	if len(fields) <= 19 || string(fields[0]) == "Z" {
		return discordProcess{}
	}
	ticks, err := strconv.ParseInt(string(fields[19]), 10, 64)
	if err != nil {
		return discordProcess{}
	}
	return discordProcess{pid: pid, ticks: ticks}
}

func findDiscord() discordProcess {
	entries, _ := os.ReadDir("/proc")
	var legacy discordProcess
	for _, entry := range entries {
		pid := entry.Name()
		if !entry.IsDir() || strings.Trim(pid, "0123456789") != "" {
			continue
		}
		info, err := entry.Info()
		if err != nil || info.Sys().(*syscall.Stat_t).Uid != uint32(os.Getuid()) {
			continue
		}
		dir := filepath.Join("/proc", pid)
		comm, _ := os.ReadFile(filepath.Join(dir, "comm"))
		name := strings.TrimSuffix(string(comm), "\n")
		if name != "Discord" && name != "discord-phoenix" {
			continue
		}
		exe, _ := os.Readlink(filepath.Join(dir, "exe"))
		if strings.TrimSuffix(filepath.Base(exe), " (deleted)") != name {
			continue
		}
		args, err := os.ReadFile(filepath.Join(dir, "cmdline"))
		if err != nil || len(args) == 0 || bytes.Contains(args, []byte("\x00--type=")) {
			continue
		}
		if proc := processIdentity(pid); proc.pid != "" {
			if name == "discord-phoenix" {
				proc.phoenix = true
				return proc
			}
			legacy = proc
		}
	}
	return legacy
}

func processStart(proc discordProcess) time.Time {
	stat, _ := os.ReadFile("/proc/stat")
	hz := clockTicks()
	if hz <= 0 {
		return time.Time{}
	}
	for _, line := range strings.Split(string(stat), "\n") {
		if value, ok := strings.CutPrefix(line, "btime "); ok {
			if boot, err := strconv.ParseInt(value, 10, 64); err == nil {
				return time.Unix(boot+proc.ticks/hz, 0)
			}
		}
	}
	return time.Time{}
}

type callState struct {
	proc        discordProcess
	since       time.Time
	legacySince string
	file        *os.File
	connected   bool
}

func (s *callState) close() {
	if s.file != nil {
		s.file.Close()
		s.file = nil
	}
	s.connected = false
}

func (s *callState) readPhoenixLine(line string) {
	var event struct {
		Time    time.Time `json:"timestamp"`
		Target  string    `json:"target"`
		Message string    `json:"message"`
		Fields  struct {
			Context string `json:"context"`
			State   string `json:"state"`
		} `json:"fields"`
	}
	if json.Unmarshal([]byte(line), &event) != nil || event.Time.IsZero() || event.Time.Before(s.since) ||
		event.Target != "libdiscord::ops::voice" || event.Fields.Context != "default" {
		return
	}
	switch event.Message {
	case "voice: call state":
		s.connected = event.Fields.State == "connected"
	case "voice: call ended":
		s.connected = false
	}
}

func (s *callState) readEvents(file *os.File) error {
	r := bufio.NewReader(file)
	for {
		line, err := r.ReadString('\n')
		if err == io.EOF {
			if len(line) > 0 {
				_, err := file.Seek(-int64(len(line)), io.SeekCurrent)
				return err // retry a partially written line next time
			}
			return nil
		}
		if err != nil {
			return err
		}
		if s.proc.phoenix {
			s.readPhoenixLine(line)
			continue
		}
		if len(line) < 20 || line[0] != '[' || line[1:20] < s.legacySince {
			continue
		}
		if strings.Contains(line, "[BUILD INFO]") || strings.Contains(line, "splashScreenPreload: signalReady") {
			s.connected = false
		}
		if match := voiceLine.FindStringSubmatch(line); match != nil {
			s.connected = match[1] == "RTC_CONNECTED"
		}
	}
}

func (s *callState) inCall() bool {
	config, err := os.UserConfigDir()
	if err != nil {
		return false
	}
	proc := s.proc
	if proc.pid == "" || processIdentity(proc.pid).ticks != proc.ticks {
		proc = findDiscord()
	}
	if proc != s.proc {
		s.close()
		s.proc = proc
		s.since = time.Time{}
	}
	if proc.pid == "" {
		return false
	}
	root := filepath.Join(config, "discord")
	path := filepath.Join(root, "logs", "renderer_js.log")
	if proc.phoenix {
		path = filepath.Join(root, "phoenix", "logs", "discord-desktop.log")
	}
	if s.since.IsZero() {
		s.since = processStart(proc)
		if s.since.IsZero() {
			return false
		}
		if !proc.phoenix {
			s.legacySince = s.since.Local().Format("2006-01-02 15:04:05")
			if old, err := os.Open(filepath.Join(root, "logs", "renderer_js.old.log")); err == nil {
				_ = s.readEvents(old)
				old.Close()
			}
		}
	}
	if err := s.follow(path); err != nil {
		s.close()
	}
	return s.connected
}

func (s *callState) follow(path string) error {
	info, err := os.Stat(path)
	if err != nil {
		return err
	}
	if s.file != nil {
		opened, err := s.file.Stat()
		if err != nil {
			return err
		}
		if !os.SameFile(opened, info) {
			if err := s.readEvents(s.file); err != nil {
				return err
			}
			s.file.Close()
			s.file = nil
		} else if pos, err := s.file.Seek(0, io.SeekCurrent); err != nil {
			return err
		} else if opened.Size() < pos {
			s.connected = false
			if _, err := s.file.Seek(0, io.SeekStart); err != nil {
				return err
			}
		}
	}
	if s.file == nil {
		s.file, err = os.Open(path)
		if err != nil {
			return err
		}
	}
	return s.readEvents(s.file)
}
