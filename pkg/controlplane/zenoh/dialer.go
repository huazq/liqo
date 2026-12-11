// Copyright 2019-2026 The Liqo Authors
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//      http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

// Package zenoh configures Kubernetes API clients to reach a local ZBT listener.
package zenoh

import (
	"context"
	"errors"
	"fmt"
	"net"
	"syscall"
	"time"

	corev1 "k8s.io/api/core/v1"
	"k8s.io/client-go/rest"

	"github.com/liqotech/liqo/pkg/consts"
)

const (
	listenerDialTimeout        = 10 * time.Second
	listenerDialAttemptTimeout = 3 * time.Second
	listenerDialInitialDelay   = 250 * time.Millisecond
	listenerDialMaxDelay       = 2 * time.Second
)

// ConfigureDialer installs a Dial function when the identity secret declares a
// local ZBT listener. The REST host is deliberately left untouched so TLS uses
// the original remote API server name and certificate authority.
func ConfigureDialer(config *rest.Config, secret *corev1.Secret) error {
	if config == nil {
		return fmt.Errorf("REST config is nil")
	}

	address, found := secret.Annotations[consts.ZenohControlPlaneListenerAnnotation]
	if !found || address == "" {
		if secret.Annotations[consts.ZenohControlPlaneRequiredAnnotation] == "true" {
			return fmt.Errorf("Zenoh control-plane listener annotation is required on Secret %q", secret.Name)
		}
		return nil
	}
	return ConfigureDialerForAddress(config, address)
}

// ConfigureDialerForAddress installs a local ZBT listener as the TCP
// destination while preserving config.Host for HTTP Host and TLS validation.
func ConfigureDialerForAddress(config *rest.Config, address string) error {
	if config == nil {
		return fmt.Errorf("REST config is nil")
	}
	if _, _, err := net.SplitHostPort(address); err != nil {
		return fmt.Errorf("invalid Zenoh control-plane listener address %q: %w", address, err)
	}

	dialer := &net.Dialer{Timeout: listenerDialAttemptTimeout, KeepAlive: 30 * time.Second}
	config.Dial = func(ctx context.Context, network, _ string) (net.Conn, error) {
		return dialListener(ctx, network, address, dialer.DialContext)
	}
	return nil
}

// Retry only connection establishment. Once a connection is handed to the API
// transport, client-go's informers and workqueues own request/watch recovery;
// replaying requests here could duplicate writes or interactive operations.
func dialListener(ctx context.Context, network, address string,
	dial func(context.Context, string, string) (net.Conn, error)) (net.Conn, error) {
	ctx, cancel := context.WithTimeout(ctx, listenerDialTimeout)
	defer cancel()
	delay := listenerDialInitialDelay
	for {
		if err := ctx.Err(); err != nil {
			return nil, err
		}
		conn, err := dial(ctx, network, address)
		if err == nil {
			return conn, nil
		}
		if !retryListenerDial(err) {
			return nil, err
		}
		timer := time.NewTimer(delay)
		select {
		case <-ctx.Done():
			timer.Stop()
			return nil, &net.OpError{Op: "dial Zenoh listener " + address, Net: network, Err: ctx.Err()}
		case <-timer.C:
		}
		delay = min(2*delay, listenerDialMaxDelay)
	}
}

func retryListenerDial(err error) bool {
	var dnsError *net.DNSError
	if errors.As(err, &dnsError) {
		// A newly recreated listener Service may not have reached DNS yet.
		return dnsError.IsNotFound || dnsError.IsTimeout || dnsError.IsTemporary
	}
	var netError net.Error
	return (errors.As(err, &netError) && netError.Timeout()) ||
		errors.Is(err, syscall.ECONNREFUSED) || errors.Is(err, syscall.ECONNRESET) ||
		errors.Is(err, syscall.ECONNABORTED) || errors.Is(err, syscall.EHOSTUNREACH) || errors.Is(err, syscall.ENETUNREACH)
}
