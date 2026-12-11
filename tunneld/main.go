// tunneld holds the public addresses of a native Daedalus: a tunnel by the provider the operator chose,
// and the router behind it, which shows agent links and shared services and nothing else; and, when the
// operator opened the whole app to their phone, a second address in front of the host's remote door.
//
// It is a program of its own so that what a virus scanner, or a crash, or a vendor's client does to it
// costs only the public address. The launcher starts it when the operator turns the address on, and it
// ends when the launcher does: the pipe on its stdin closes however the launcher went, so an address
// never goes on answering for an app that is closed.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"os"
	"os/signal"
	"path/filepath"
	"sync"
	"syscall"
	"time"
)

// version is stamped at build time.
var version = "dev"

func main() {
	log.SetFlags(log.LstdFlags)
	if len(os.Args) < 2 {
		fmt.Fprintln(os.Stderr, "usage: tunneld serve <dir> | tunneld version")
		os.Exit(2)
	}
	switch os.Args[1] {
	case "version":
		fmt.Println(version)
	case "serve":
		if len(os.Args) != 3 {
			fmt.Fprintln(os.Stderr, "usage: tunneld serve <dir>")
			os.Exit(2)
		}
		if err := serve(os.Args[2]); err != nil {
			log.Printf("tunneld: %v", err)
			os.Exit(1)
		}
	default:
		fmt.Fprintf(os.Stderr, "tunneld: no such command: %s\n", os.Args[1])
		os.Exit(2)
	}
}

func readJSON(path string, into any) error {
	body, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	return json.Unmarshal(body, into)
}

func serve(dir string) error {
	// Tailscale's client uploads its logs by default. This node serves one router and nobody asked for that.
	_ = os.Setenv("TS_NO_LOGS_NO_SUPPORT", "true")
	var config Config
	if err := readJSON(filepath.Join(dir, "config.json"), &config); err != nil {
		return fmt.Errorf("the configuration: %w", err)
	}
	var secrets Secrets
	if err := readJSON(filepath.Join(dir, "secrets.json"), &secrets); err != nil && !errors.Is(err, os.ErrNotExist) {
		return fmt.Errorf("the secrets file: %w", err)
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	// The launcher holds the other end of stdin. A read that ends means the launcher is gone.
	go func() {
		_, _ = io.Copy(io.Discard, os.Stdin)
		log.Printf("the launcher is gone; closing the address")
		stop()
	}()
	status := newStatusFile(dir, config, log.Printf)
	router, app, err := newProviders(config, secrets, dir)
	if err != nil {
		failure := failureOf(err)
		for _, side := range wanted(config) {
			status.change(side, func(e *Endpoint) { e.State, e.Code, e.Detail = StateFailed, failure.Code, failure.Detail })
		}
		<-ctx.Done()
		return nil
	}
	var daemons []*Daemon
	if config.Router {
		daemons = append(daemons, newRouterDaemon(router, config, status, dir, log.Printf))
	}
	if config.AppPort != "" {
		d := newAppDaemon(app, config, status, dir, log.Printf)
		d.countsWakes = !config.Router
		if config.Router && config.Provider == "ngrok" {
			// A second ngrok session that won the race would take the one a free plan allows from the
			// router, which then reads as a refused token. The router goes first, and the app's is the one
			// told the plan allows no second address.
			d.before = func(ctx context.Context) { routerSettled(ctx, status, time.Second) }
		}
		daemons = append(daemons, d)
	}
	if len(daemons) == 0 {
		status.update(func(*Status) {})
		<-ctx.Done()
		return nil
	}
	var running sync.WaitGroup
	for _, d := range daemons {
		running.Add(1)
		go func(d *Daemon) {
			defer running.Done()
			if err := d.Run(ctx); err != nil {
				log.Printf("%s: %v", d.side.name, err)
				status.change(d.side, func(e *Endpoint) { e.State, e.Code, e.Detail = StateFailed, CodeOther, err.Error() })
			}
		}(d)
	}
	running.Wait()
	return nil
}

// wanted are the addresses the configuration asks for.
func wanted(config Config) []endpointSide {
	var sides []endpointSide
	if config.Router {
		sides = append(sides, routerSide)
	}
	if config.AppPort != "" {
		sides = append(sides, appSide)
	}
	return sides
}

// routerSettled waits until the router's address has come up or failed.
func routerSettled(ctx context.Context, status *statusFile, every time.Duration) {
	for ctx.Err() == nil {
		switch status.endpoint(routerSide).State {
		case StateUp, StateFailed, StateReconnecting:
			return
		}
		select {
		case <-ctx.Done():
		case <-time.After(every):
		}
	}
}
