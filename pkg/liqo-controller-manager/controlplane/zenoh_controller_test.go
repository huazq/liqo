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
	"testing"

	"github.com/ofershap/json5"
	appsv1 "k8s.io/api/apps/v1"
	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/types"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/client/fake"

	liqov1beta1 "github.com/liqotech/liqo/apis/core/v1beta1"
	"github.com/liqotech/liqo/pkg/consts"
)

func TestReconcileCreatesAndAnnotatesZenohAccessPath(t *testing.T) {
	t.Parallel()
	ctx := context.Background()
	scheme := runtime.NewScheme()
	if err := corev1.AddToScheme(scheme); err != nil {
		t.Fatal(err)
	}
	if err := appsv1.AddToScheme(scheme); err != nil {
		t.Fatal(err)
	}
	if err := liqov1beta1.AddToScheme(scheme); err != nil {
		t.Fatal(err)
	}

	access := &liqov1beta1.RemoteAPIAccess{ObjectMeta: metav1.ObjectMeta{Name: "remote-a", Namespace: "liqo"},
		Spec: liqov1beta1.RemoteAPIAccessSpec{RemoteClusterID: "remote-a"}}
	identitySecret := &corev1.Secret{ObjectMeta: metav1.ObjectMeta{Name: "identity", Namespace: "tenant-a", Labels: map[string]string{
		consts.RemoteClusterID: "remote-a",
	}}}
	kubernetesService := &corev1.Service{ObjectMeta: metav1.ObjectMeta{Name: kubernetesServiceName, Namespace: kubernetesServiceNS},
		Spec: corev1.ServiceSpec{ClusterIP: "10.43.0.1"}}
	config := &corev1.Secret{ObjectMeta: metav1.ObjectMeta{Name: "zenoh-config", Namespace: "liqo"},
		Data: map[string][]byte{"config.json5": []byte("{}")}}
	cl := fake.NewClientBuilder().WithScheme(scheme).WithStatusSubresource(&liqov1beta1.RemoteAPIAccess{}).
		WithObjects(access, identitySecret, kubernetesService, config).Build()
	reconciler := &ZenohRemoteAPIAccessReconciler{Client: cl, Scheme: scheme, LiqoNamespace: "liqo", LocalClusterID: "local-a", BridgeImage: "example/zbt:test", ConfigSecretName: "zenoh-config", ConfigSecretKey: "config.json5"}

	if _, err := reconciler.Reconcile(ctx, ctrl.Request{NamespacedName: types.NamespacedName{Name: access.Name, Namespace: access.Namespace}}); err != nil {
		t.Fatal(err)
	}

	var listener corev1.Service
	if err := cl.Get(ctx, types.NamespacedName{Name: listenerNamePrefix + "remote-a", Namespace: "liqo"}, &listener); err != nil {
		t.Fatal(err)
	}
	if listener.Spec.Type != corev1.ServiceTypeNodePort {
		t.Fatalf("expected NodePort listener, got %s", listener.Spec.Type)
	}
	if len(listener.Spec.Ports) != 1 || listener.Spec.Ports[0].Port != bridgePort {
		t.Fatalf("unexpected listener ports: %#v", listener.Spec.Ports)
	}

	var backend, listenerDeployment appsv1.Deployment
	if err := cl.Get(ctx, types.NamespacedName{Name: backendName, Namespace: "liqo"}, &backend); err != nil {
		t.Fatal(err)
	}
	if err := cl.Get(ctx, types.NamespacedName{Name: listenerNamePrefix + "remote-a", Namespace: "liqo"}, &listenerDeployment); err != nil {
		t.Fatal(err)
	}
	if got := backend.Spec.Template.Spec.Containers[0].Args[1]; got != "local-a/10.43.0.1:443" {
		t.Fatalf("unexpected backend target %q", got)
	}
	if got := listenerDeployment.Spec.Template.Spec.Containers[0].Args[1]; got != "remote-a/0.0.0.0:8443,proto=raw" {
		t.Fatalf("unexpected listener endpoint %q", got)
	}
	if got := listenerDeployment.Spec.Template.Spec.Containers[0].Args[7]; got != "0.0.0.0:9100" {
		t.Fatalf("unexpected metrics address %q", got)
	}
	for _, deployment := range []*appsv1.Deployment{&backend, &listenerDeployment} {
		if got := deployment.Spec.Template.Spec.Volumes[0].Secret.SecretName; got != bridgeConfigSecretName {
			t.Fatalf("%s does not mount the configuration with retry defaults: %q", deployment.Name, got)
		}
	}
	var bridgeConfig, sourceConfig corev1.Secret
	if err := cl.Get(ctx, types.NamespacedName{Name: bridgeConfigSecretName, Namespace: "liqo"}, &bridgeConfig); err != nil {
		t.Fatal(err)
	}
	var effective struct {
		Connect struct {
			Timeout int `json:"timeout_ms"`
			Retry   struct {
				Initial int `json:"period_init_ms"`
			} `json:"retry"`
		} `json:"connect"`
	}
	if err := json5.Unmarshal(bridgeConfig.Data["config.json5"], &effective); err != nil {
		t.Fatal(err)
	}
	if effective.Connect.Timeout != -1 || effective.Connect.Retry.Initial != 1000 {
		t.Fatalf("bridge did not receive retry defaults: %s", bridgeConfig.Data["config.json5"])
	}
	if err := cl.Get(ctx, types.NamespacedName{Name: config.Name, Namespace: "liqo"}, &sourceConfig); err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(config.Data, sourceConfig.Data) {
		t.Fatal("operator-owned source configuration was modified")
	}

	var secret corev1.Secret
	if err := cl.Get(ctx, types.NamespacedName{Name: "identity", Namespace: "tenant-a"}, &secret); err != nil {
		t.Fatal(err)
	}
	wantAddress := listenerNamePrefix + "remote-a.liqo.svc:8443"
	if got := secret.Annotations[consts.ZenohControlPlaneListenerAnnotation]; got != wantAddress {
		t.Fatalf("expected identity listener %q, got %q", wantAddress, got)
	}
}

func TestReconcileReloadsBridgeConfiguration(t *testing.T) {
	t.Parallel()
	ctx := context.Background()
	scheme := runtime.NewScheme()
	for _, add := range []func(*runtime.Scheme) error{corev1.AddToScheme, appsv1.AddToScheme, liqov1beta1.AddToScheme} {
		if err := add(scheme); err != nil {
			t.Fatal(err)
		}
	}
	access := &liqov1beta1.RemoteAPIAccess{ObjectMeta: metav1.ObjectMeta{Name: "remote-a", Namespace: "liqo"},
		Spec: liqov1beta1.RemoteAPIAccessSpec{RemoteClusterID: "remote-a"}}
	config := &corev1.Secret{ObjectMeta: metav1.ObjectMeta{Name: "zenoh-config", Namespace: "liqo"},
		Data: map[string][]byte{"config.json5": []byte("{}"), "tls.crt": []byte("old-certificate")}}
	service := &corev1.Service{ObjectMeta: metav1.ObjectMeta{Name: kubernetesServiceName, Namespace: kubernetesServiceNS},
		Spec: corev1.ServiceSpec{ClusterIP: "10.43.0.1"}}
	cl := fake.NewClientBuilder().WithScheme(scheme).WithStatusSubresource(&liqov1beta1.RemoteAPIAccess{}).
		WithObjects(access, config, service).Build()
	r := &ZenohRemoteAPIAccessReconciler{Client: cl, Scheme: scheme, LiqoNamespace: "liqo", LocalClusterID: "local-a",
		BridgeImage: "example/zbt:test", ConfigSecretName: config.Name, ConfigSecretKey: "config.json5"}
	request := ctrl.Request{NamespacedName: types.NamespacedName{Name: access.Name, Namespace: access.Namespace}}
	checksums := func() map[string]string {
		t.Helper()
		result := map[string]string{}
		for _, name := range []string{backendName, listenerNamePrefix + "remote-a"} {
			var deployment appsv1.Deployment
			if err := cl.Get(ctx, types.NamespacedName{Namespace: "liqo", Name: name}, &deployment); err != nil {
				t.Fatal(err)
			}
			result[name] = deployment.Spec.Template.Annotations["liqo.io/zenoh-config-checksum"]
		}
		return result
	}
	if _, err := r.Reconcile(ctx, request); err != nil {
		t.Fatal(err)
	}
	before := checksums()
	config.Data["tls.crt"] = []byte("new-certificate")
	if err := cl.Update(ctx, config); err != nil {
		t.Fatal(err)
	}
	if _, err := r.Reconcile(ctx, request); err != nil {
		t.Fatal(err)
	}
	for name, after := range checksums() {
		if before[name] == "" || after == before[name] {
			t.Errorf("%s Pod configuration did not change after certificate rotation", name)
		}
	}
	var goodConfig corev1.Secret
	key := types.NamespacedName{Name: bridgeConfigSecretName, Namespace: "liqo"}
	if err := cl.Get(ctx, key, &goodConfig); err != nil {
		t.Fatal(err)
	}
	if string(goodConfig.Data["tls.crt"]) != "new-certificate" {
		t.Fatal("runtime configuration did not receive the rotated certificate")
	}
	before = checksums()
	config.Data["config.json5"] = []byte("{invalid")
	if err := cl.Update(ctx, config); err != nil {
		t.Fatal(err)
	}
	if _, err := r.Reconcile(ctx, request); err == nil {
		t.Fatal("expected invalid source configuration to fail reconciliation")
	}
	var afterInvalid corev1.Secret
	if err := cl.Get(ctx, key, &afterInvalid); err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(goodConfig.Data, afterInvalid.Data) || !reflect.DeepEqual(before, checksums()) {
		t.Fatal("invalid source configuration replaced a working bridge configuration")
	}
}
