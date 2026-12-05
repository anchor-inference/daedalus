package main

import (
	"net"
	"strconv"
	"syscall"
	"testing"
	"time"
)

// A probe that connects a port to itself must not leave it unbindable. The kernel gives a connection
// to a free port that very port as its source now and then, the connection opens onto itself, and a
// plain close kept the port in TIME_WAIT for a minute: the port the probe had just called free then
// refused the bind it was chosen for. Here the self-connection is made on purpose, by naming the
// source port, so the case the kernel produces at random is produced every time.
func TestAProbeThatConnectsAPortToItselfLeavesItFree(t *testing.T) {
	selfConnect := func(port int, control func(string, string, syscall.RawConn) error) {
		t.Helper()
		dialer := net.Dialer{Timeout: time.Second, LocalAddr: &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1), Port: port}, Control: control}
		conn, err := dialer.Dial("tcp", net.JoinHostPort("127.0.0.1", strconv.Itoa(port)))
		if err != nil {
			t.Skipf("this kernel did not connect %d to itself: %v", port, err)
		}
		if conn.LocalAddr().String() != conn.RemoteAddr().String() {
			t.Fatalf("not a self-connection: %s to %s", conn.LocalAddr(), conn.RemoteAddr())
		}
		conn.Close()
	}
	bindable := func(port int) error {
		listener, err := net.Listen("tcp", net.JoinHostPort("127.0.0.1", strconv.Itoa(port)))
		if err == nil {
			listener.Close()
		}
		return err
	}

	// The fault this guards against, shown first: closed normally, the port is lost to a bind.
	port, err := systemPort()
	if err != nil {
		t.Fatal(err)
	}
	selfConnect(port, nil)
	if bindable(port) == nil {
		t.Skip("a closed self-connection left no TIME_WAIT on this kernel; nothing to guard")
	}

	port, err = systemPort()
	if err != nil {
		t.Fatal(err)
	}
	selfConnect(port, resetOnClose)
	if err := bindable(port); err != nil {
		t.Fatalf("the probe's own connection left %d unbindable: %v", port, err)
	}
}
