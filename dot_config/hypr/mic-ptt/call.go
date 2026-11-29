package main

import (
	"bufio"
	"bytes"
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
	pid   string
	ticks int64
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
	return discordProcess{pid, ticks}
}

func findDiscord() discordProcess {
	entries, _ := os.ReadDir("/proc")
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
		if string(comm) != "Discord\n" {
			continue
		}
		exe, _ := os.Readlink(filepath.Join(dir, "exe"))
		if strings.TrimSuffix(filepath.Base(exe), " (deleted)") != "Discord" {
			continue
		}
		args, err := os.ReadFile(filepath.Join(dir, "cmdline"))
		if err == nil && !bytes.Contains(args, []byte("--type=")) {
			if proc := processIdentity(pid); proc.pid != "" {
				return proc
			}
		}
	}
	return discordProcess{}
}

func processStart(proc discordProcess) string {
	stat, _ := os.ReadFile("/proc/stat")
	hz := clockTicks()
	if hz <= 0 {
		return ""
	}
	for _, line := range strings.Split(string(stat), "\n") {
		if value, ok := strings.CutPrefix(line, "btime "); ok {
			if boot, err := strconv.ParseInt(value, 10, 64); err == nil {
				return time.Unix(boot+proc.ticks/hz, 0).Local().Format("2006-01-02 15:04:05")
			}
		}
	}
	return ""
}

type callState struct {
	proc      discordProcess
	since     string
	file      *os.File
	connected bool
}

func (s *callState) close() {
	if s.file != nil {
		s.file.Close()
		s.file = nil
	}
	s.connected = false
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
		if len(line) < 20 || line[0] != '[' || line[1:20] < s.since {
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
	home, err := os.UserHomeDir()
	if err != nil {
		return false
	}
	dir := filepath.Join(home, ".config", "discord", "logs")
	proc := s.proc
	if proc.pid == "" || processIdentity(proc.pid) != proc {
		proc = findDiscord()
	}
	if proc != s.proc {
		s.close()
		s.proc = proc
		s.since = ""
	}
	if proc.pid == "" {
		return false
	}
	if s.since == "" {
		s.since = processStart(proc)
		if s.since == "" {
			return false
		}
		if old, err := os.Open(filepath.Join(dir, "renderer_js.old.log")); err == nil {
			_ = s.readEvents(old)
			old.Close()
		}
	}
	if err := s.follow(filepath.Join(dir, "renderer_js.log")); err != nil {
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
