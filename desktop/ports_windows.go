//go:build windows

package main

import "syscall"

// resetOnClose makes a probe's connection end with a reset rather than a close, so that it leaves no
// TIME_WAIT behind on either end (loopbackAnswers).
func resetOnClose(_, _ string, raw syscall.RawConn) error {
	var err error
	if controlErr := raw.Control(func(fd uintptr) {
		err = syscall.SetsockoptLinger(syscall.Handle(fd), syscall.SOL_SOCKET, syscall.SO_LINGER, &syscall.Linger{Onoff: 1, Linger: 0})
	}); controlErr != nil {
		return controlErr
	}
	return err
}
