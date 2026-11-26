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

package controlplane

import (
	"context"
	"reflect"
	"strconv"
	"strings"
	"testing"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/utils/ptr"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/client/fake"
	"sigs.k8s.io/controller-runtime/pkg/client/interceptor"

	"github.com/liqotech/liqo/pkg/consts"
)

func TestConfigSecretSyncRequiresNamespaceAndCopyAuthorization(t *testing.T) {
	t.Parallel()
	ctx := context.Background()
	scheme := runtime.NewScheme()
	_ = corev1.AddToScheme(scheme)
	source := &corev1.Secret{ObjectMeta: metav1.ObjectMeta{Name: "zenoh-config", Namespace: "liqo"}, Type: corev1.SecretTypeOpaque, Data: map[string][]byte{"config.json5": []byte("{}"), "tls.crt": []byte("new-certificate"), "tls.key": []byte("private-not-for-logs")}}
	namespace := func(name, authorization string, tenant bool) *corev1.Namespace {
		return &corev1.Namespace{ObjectMeta: metav1.ObjectMeta{Name: name, Labels: map[string]string{consts.TenantNamespaceLabel: strconv.FormatBool(tenant)}, Annotations: map[string]string{consts.ZenohConfigSourceAnnotation: authorization}}}
	}
	copySecret := func(namespace, name, reference string, managed bool) *corev1.Secret {
		return &corev1.Secret{ObjectMeta: metav1.ObjectMeta{Name: name, Namespace: namespace, Labels: map[string]string{consts.ZenohConfigManagedLabel: strconv.FormatBool(managed), "keep": "label"}, Annotations: map[string]string{consts.ZenohConfigSourceAnnotation: reference, "keep": "annotation"}}, Type: corev1.SecretTypeOpaque, Data: map[string][]byte{"tls.crt": []byte("old"), "removed.pem": []byte("obsolete")}}
	}
	good := copySecret("tenant-a", "a-good", "liqo/zenoh-config", true)
	unchanged := []*corev1.Secret{copySecret("tenant-a", "unmanaged", "liqo/zenoh-config", false), copySecret("tenant-a", "other-source", "other/zenoh-config", true), copySecret("tenant-unapproved", "copy", "liqo/zenoh-config", true), copySecret("application", "copy", "liqo/zenoh-config", true)}
	immutable := copySecret("tenant-a", "immutable", "liqo/zenoh-config", true)
	immutable.Immutable = ptr.To(true)
	last := copySecret("tenant-a", "z-good", "liqo/zenoh-config", true)
	objects := []client.Object{source, namespace("tenant-a", "liqo/zenoh-config", true), namespace("tenant-unapproved", "", true), namespace("application", "liqo/zenoh-config", false), good, immutable, last}
	for _, secret := range unchanged {
		objects = append(objects, secret)
	}
	cl := fake.NewClientBuilder().WithScheme(scheme).WithObjects(objects...).Build()
	r := &ZenohConfigSecretReconciler{Client: cl, LiqoNamespace: "liqo", ConfigSecretName: "zenoh-config"}
	_, err := r.Reconcile(ctx, ctrl.Request{NamespacedName: client.ObjectKeyFromObject(source)})
	if err == nil || !strings.Contains(err.Error(), "immutable") {
		t.Fatalf("expected immutable copy error, got %v", err)
	}
	if strings.Contains(err.Error(), "private-not-for-logs") {
		t.Fatal("error contains secret contents")
	}
	for _, expected := range []*corev1.Secret{good, last} {
		var got corev1.Secret
		if err := cl.Get(ctx, client.ObjectKeyFromObject(expected), &got); err != nil {
			t.Fatal(err)
		}
		if !reflect.DeepEqual(got.Data, source.Data) {
			t.Errorf("copy %s not synchronized, including removed keys", expected.Name)
		}
		if got.Labels["keep"] != "label" || got.Annotations["keep"] != "annotation" {
			t.Error("copy metadata changed")
		}
	}
	for _, expected := range append(unchanged, immutable) {
		var got corev1.Secret
		_ = cl.Get(ctx, client.ObjectKeyFromObject(expected), &got)
		if !reflect.DeepEqual(got.Data, expected.Data) {
			t.Errorf("unapproved or immutable copy %s/%s was modified", expected.Namespace, expected.Name)
		}
	}
}

func TestConfigSecretSyncIsIdempotentAndRepairsCopyDrift(t *testing.T) {
	t.Parallel()
	ctx := context.Background()
	scheme := runtime.NewScheme()
	_ = corev1.AddToScheme(scheme)
	source := &corev1.Secret{ObjectMeta: metav1.ObjectMeta{Name: "zenoh-config", Namespace: "liqo"}, Data: map[string][]byte{"tls.crt": []byte("current")}}
	namespace := &corev1.Namespace{ObjectMeta: metav1.ObjectMeta{Name: "tenant", Labels: map[string]string{consts.TenantNamespaceLabel: "true"}, Annotations: map[string]string{consts.ZenohConfigSourceAnnotation: "liqo/zenoh-config"}}}
	copy := source.DeepCopy()
	copy.Namespace = "tenant"
	copy.Labels = map[string]string{consts.ZenohConfigManagedLabel: "true"}
	copy.Annotations = map[string]string{consts.ZenohConfigSourceAnnotation: "liqo/zenoh-config"}
	patches := 0
	cl := fake.NewClientBuilder().WithScheme(scheme).WithObjects(source, namespace, copy).WithInterceptorFuncs(interceptor.Funcs{Patch: func(ctx context.Context, c client.WithWatch, obj client.Object, patch client.Patch, opts ...client.PatchOption) error {
		patches++
		return c.Patch(ctx, obj, patch, opts...)
	}}).Build()
	r := &ZenohConfigSecretReconciler{Client: cl, LiqoNamespace: "liqo", ConfigSecretName: "zenoh-config"}
	if _, err := r.Reconcile(ctx, ctrl.Request{NamespacedName: client.ObjectKeyFromObject(source)}); err != nil {
		t.Fatal(err)
	}
	if patches != 0 {
		t.Fatal("unchanged copies were patched")
	}
	copy.Data["tls.crt"] = []byte("drift")
	if err := cl.Update(ctx, copy); err != nil {
		t.Fatal(err)
	}
	if _, err := r.Reconcile(ctx, ctrl.Request{NamespacedName: client.ObjectKeyFromObject(copy)}); err != nil {
		t.Fatal(err)
	}
	var got corev1.Secret
	_ = cl.Get(ctx, client.ObjectKeyFromObject(copy), &got)
	if patches != 1 || !reflect.DeepEqual(got.Data, source.Data) {
		t.Fatal("copy drift was not repaired")
	}
}
