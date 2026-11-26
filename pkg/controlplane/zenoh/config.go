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

package zenoh

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"

	corev1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/types"
	"sigs.k8s.io/controller-runtime/pkg/client"

	"github.com/liqotech/liqo/pkg/consts"
)

// IsManagedConfigSecret identifies explicitly registered configuration copies.
func IsManagedConfigSecret(object metav1.Object) bool {
	return object.GetLabels()[consts.ZenohConfigManagedLabel] == "true" &&
		object.GetAnnotations()[consts.ZenohConfigSourceAnnotation] != ""
}

// ConfigChecksum hashes file names and contents, including removed files. Secret
// metadata does not affect the checksum and therefore does not restart Pods.
func ConfigChecksum(data map[string][]byte) string {
	encoded, _ := json.Marshal(data) // A map of byte slices is always JSON-serializable.
	checksum := sha256.Sum256(encoded)
	return hex.EncodeToString(checksum[:])
}

// SetConfigChecksum makes the owning workload controller reload managed Zenoh
// configuration through a normal Deployment rollout. Unmanaged volumes are ignored.
func SetConfigChecksum(ctx context.Context, reader client.Reader, namespace string, template *corev1.PodTemplateSpec) error {
	checksums := map[string][]byte{}
	for _, volume := range template.Spec.Volumes {
		if volume.Secret == nil {
			continue
		}
		var secret corev1.Secret
		if err := reader.Get(ctx, types.NamespacedName{Namespace: namespace, Name: volume.Secret.SecretName}, &secret); err != nil {
			if apierrors.IsNotFound(err) {
				continue
			}
			return fmt.Errorf("reading gateway configuration Secret %s/%s: %w", namespace, volume.Secret.SecretName, err)
		}
		if IsManagedConfigSecret(&secret) {
			checksums[secret.Name] = []byte(ConfigChecksum(secret.Data))
		}
	}
	if len(checksums) == 0 {
		delete(template.Annotations, consts.ZenohConfigChecksumAnnotation)
		return nil
	}
	if template.Annotations == nil {
		template.Annotations = map[string]string{}
	}
	template.Annotations[consts.ZenohConfigChecksumAnnotation] = ConfigChecksum(checksums)
	return nil
}
