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
	"fmt"
	"io"
	"sort"

	"github.com/ofershap/json5"
)

// BridgeConfigWithRetry supplies missing Zenoh SDK connection retry settings.
// Explicit settings, endpoint options, TLS credentials and other configuration
// remain operator-controlled. The caller stores the result separately from the
// source Secret; the bridge itself has no command-line flags for these settings.
func BridgeConfigWithRetry(data []byte) ([]byte, error) {
	decoder := json5.NewDecoder(bytes.NewReader(data))
	decoder.UseNumber()
	var config map[string]interface{}
	if err := decoder.Decode(&config); err != nil || config == nil {
		// Parser errors can include Secret contents, including inline credentials.
		return nil, fmt.Errorf("Zenoh configuration must be a JSON5 object")
	}
	var trailing interface{}
	if err := decoder.Decode(&trailing); err != io.EOF {
		return nil, fmt.Errorf("Zenoh configuration must contain exactly one JSON5 object")
	}
	connect, err := configObject(config, "connect")
	if err != nil {
		return nil, err
	}
	retry, err := configObject(connect, "retry")
	if err != nil {
		return nil, err
	}
	for key, value := range map[string]interface{}{"timeout_ms": -1, "exit_on_failure": false} {
		if connect[key] == nil {
			connect[key] = value
		}
	}
	for key, value := range map[string]interface{}{
		"period_init_ms": 1000, "period_max_ms": 4000, "period_increase_factor": 2.0,
	} {
		if retry[key] == nil {
			retry[key] = value
		}
	}
	connect["retry"] = retry
	config["connect"] = connect
	return marshalConfigValue(config), nil
}

func configObject(parent map[string]interface{}, key string) (map[string]interface{}, error) {
	if parent[key] == nil {
		parent[key] = map[string]interface{}{}
	}
	object, ok := parent[key].(map[string]interface{})
	if !ok {
		return nil, fmt.Errorf("Zenoh configuration field %q must be an object", key)
	}
	return object, nil
}

// Preserve json.Number literals rather than converting operator-provided
// integers through float64 or encoding them as strings. Other scalar values
// are delegated to the JSON5 encoder, including NaN and Infinity.
func marshalConfigValue(value interface{}) []byte {
	var output bytes.Buffer
	switch value := value.(type) {
	case map[string]interface{}:
		keys := make([]string, 0, len(value))
		for key := range value {
			keys = append(keys, key)
		}
		sort.Strings(keys)
		output.WriteString("{\n")
		for i, key := range keys {
			if i != 0 {
				output.WriteString(",\n")
			}
			quoted, _ := json.Marshal(key)
			output.Write(quoted)
			output.WriteByte(':')
			output.Write(marshalConfigValue(value[key]))
		}
		output.WriteByte('\n')
		output.WriteByte('}')
	case []interface{}:
		output.WriteByte('[')
		for i, item := range value {
			if i != 0 {
				output.WriteByte(',')
			}
			output.Write(marshalConfigValue(item))
		}
		output.WriteByte(']')
	case json.Number:
		output.WriteString(value.String())
	default:
		// The decoder and defaults produce only supported JSON5 scalar types.
		encoded, _ := json5.Marshal(value)
		output.Write(encoded)
	}
	return output.Bytes()
}
