// Copyright 2019-2026 The Liqo Authors
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

package zenoh

import (
	"bytes"
	"encoding/json"
	"reflect"
	"strings"
	"testing"

	"github.com/ofershap/json5"
)

func TestBridgeConfigWithRetry(t *testing.T) {
	input := []byte(`{
		// The source Secret remains operator-owned JSON5.
		mode: 'client',
		connect: {endpoints: ['tls/router.example:7447'],},
		transport: {link: {tls: {connect_private_key: '/etc/zenoh/tls.key'}}},
		metadata: {counter: 9007199254740993},
	}`)
	output, err := BridgeConfigWithRetry(input)
	if err != nil {
		t.Fatal(err)
	}
	var got map[string]json.RawMessage
	if err := json.Unmarshal(output, &got); err != nil {
		t.Fatal(err)
	}
	var mode string
	if err := json5.Unmarshal(got["mode"], &mode); err != nil {
		t.Fatal(err)
	}
	if mode != "client" || !strings.Contains(string(got["transport"]), "/etc/zenoh/tls.key") ||
		!strings.Contains(string(got["metadata"]), "9007199254740993") {
		t.Fatalf("non-retry configuration changed: %s", output)
	}
	var connect struct {
		Endpoints     []string `json:"endpoints"`
		Timeout       int      `json:"timeout_ms"`
		ExitOnFailure bool     `json:"exit_on_failure"`
		Retry         struct {
			Initial int     `json:"period_init_ms"`
			Maximum int     `json:"period_max_ms"`
			Factor  float64 `json:"period_increase_factor"`
		} `json:"retry"`
	}
	if err := json5.Unmarshal(got["connect"], &connect); err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(connect.Endpoints, []string{"tls/router.example:7447"}) || connect.Timeout != -1 ||
		connect.ExitOnFailure || connect.Retry.Initial != 1000 || connect.Retry.Maximum != 4000 || connect.Retry.Factor != 2 {
		t.Fatalf("unexpected effective retry configuration: %s", got["connect"])
	}
	second, err := BridgeConfigWithRetry(output)
	if err != nil || string(second) != string(output) {
		t.Fatalf("configuration is not stable across reconciliations: %s, %v", second, err)
	}
}

func TestBridgeConfigWithRetryPreservesExplicitPolicy(t *testing.T) {
	output, err := BridgeConfigWithRetry([]byte(`{
		connect: {timeout_ms: 0, exit_on_failure: true, retry: {period_init_ms: 250, period_max_ms: 2000, period_increase_factor: 1.5}}
	}`))
	if err != nil {
		t.Fatal(err)
	}
	var got struct {
		Connect map[string]interface{} `json:"connect"`
	}
	if err := json.Unmarshal(output, &got); err != nil {
		t.Fatal(err)
	}
	if got.Connect["timeout_ms"] != float64(0) || got.Connect["exit_on_failure"] != true ||
		!reflect.DeepEqual(got.Connect["retry"], map[string]interface{}{
			"period_init_ms": float64(250), "period_max_ms": float64(2000), "period_increase_factor": 1.5,
		}) {
		t.Fatalf("explicit retry policy was overwritten: %s", output)
	}
}

func TestBridgeConfigWithRetryRejectsMalformedObjects(t *testing.T) {
	for _, input := range []string{
		``, `null`, `[]`, `{broken`, `{} {}`, `{} /* unterminated`, `{connect: []}`, `{connect: {retry: "private-value"}}`,
	} {
		t.Run(input, func(t *testing.T) {
			if _, err := BridgeConfigWithRetry([]byte(input)); err == nil {
				t.Fatal("expected invalid configuration to be rejected")
			} else if strings.Contains(err.Error(), "private-value") {
				t.Fatal("configuration error leaked a Secret value")
			}
		})
	}
}

func TestBridgeConfigAcceptsJSON5Syntax(t *testing.T) {
	for _, input := range []string{
		"{} // trailing comment\n", "{} // trailing comment", "{} /* trailing comment */\n",
		"\ufeff{metadata: {区域: 'asia'}}\u00a0",
		`{metadata: {escaped: '\x61\v', fractional: 5.e2}}`,
	} {
		t.Run(input, func(t *testing.T) {
			output, err := BridgeConfigWithRetry([]byte(input))
			if err != nil {
				t.Fatal(err)
			}
			if !json5.Valid(output) {
				t.Fatalf("generated invalid JSON5: %s", output)
			}
		})
	}
}

func TestBridgeConfigPreservesJSON5Numbers(t *testing.T) {
	output, err := BridgeConfigWithRetry([]byte(`{metadata: {
		counter: 9007199254740993, hexadecimal: 0xff, fractional: 5.e2,
		infinity: Infinity, negativeInfinity: -Infinity, nan: NaN,
	}}`))
	if err != nil {
		t.Fatal(err)
	}
	decoder := json5.NewDecoder(bytes.NewReader(output))
	decoder.UseNumber()
	var got map[string]interface{}
	if err := decoder.Decode(&got); err != nil {
		t.Fatal(err)
	}
	metadata := got["metadata"].(map[string]interface{})
	if metadata["counter"] != json.Number("9007199254740993") || metadata["hexadecimal"] != json.Number("255") ||
		metadata["fractional"] != json.Number("5.e2") || !strings.Contains(string(output), "Infinity") {
		t.Fatalf("numeric values changed: %s", output)
	}
}
