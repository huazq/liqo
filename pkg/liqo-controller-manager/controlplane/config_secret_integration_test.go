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
	"os"
	"reflect"
	"testing"
	"time"

	appsv1 "k8s.io/api/apps/v1"
	corev1 "k8s.io/api/core/v1"
	apiextv1 "k8s.io/apiextensions-apiserver/pkg/apis/apiextensions/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/envtest"
	metricsserver "sigs.k8s.io/controller-runtime/pkg/metrics/server"
	"sigs.k8s.io/yaml"

	liqov1 "github.com/liqotech/liqo/apis/core/v1beta1"
	"github.com/liqotech/liqo/pkg/consts"
)

// This test exercises informer events and real API defaulting. envtest does not
// run Pods; deployment checksum changes are verified here, and real Pod reloads
// are checked by the deployment verification.
func TestConfigRotationWithAPIServer(t *testing.T) {
	assets := os.Getenv("KUBEBUILDER_ASSETS")
	if assets == "" {
		t.Skip("set KUBEBUILDER_ASSETS to run the API server integration test")
	}
	data, err := os.ReadFile("../../../deployments/liqo/charts/liqo-crds/crds/core.liqo.io_remoteapiaccesses.yaml")
	if err != nil {
		t.Fatal(err)
	}
	crd := &apiextv1.CustomResourceDefinition{}
	if err = yaml.Unmarshal(data, crd); err != nil {
		t.Fatal(err)
	}
	environment := &envtest.Environment{BinaryAssetsDirectory: assets, CRDs: []*apiextv1.CustomResourceDefinition{crd}}
	config, err := environment.Start()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if err := environment.Stop(); err != nil {
			t.Error(err)
		}
	})
	scheme := runtime.NewScheme()
	_ = corev1.AddToScheme(scheme)
	_ = appsv1.AddToScheme(scheme)
	_ = liqov1.AddToScheme(scheme)
	manager, err := ctrl.NewManager(config, ctrl.Options{Scheme: scheme, Metrics: metricsserver.Options{BindAddress: "0"}, HealthProbeBindAddress: "0"})
	if err != nil {
		t.Fatal(err)
	}
	copies := &ZenohConfigSecretReconciler{Client: manager.GetClient(), LiqoNamespace: "liqo", ConfigSecretName: "zenoh-config"}
	if err = copies.SetupWithManager(manager); err != nil {
		t.Fatal(err)
	}
	accessController := &ZenohRemoteAPIAccessReconciler{Client: manager.GetClient(), Scheme: scheme, LiqoNamespace: "liqo", LocalClusterID: "local", BridgeImage: "example/bridge:test", ConfigSecretName: "zenoh-config", ConfigSecretKey: "config.json5"}
	if err = accessController.SetupWithManager(manager); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- manager.Start(ctx) }()
	t.Cleanup(func() {
		cancel()
		select {
		case err := <-done:
			if err != nil {
				t.Error(err)
			}
		case <-time.After(10 * time.Second):
			t.Error("manager did not stop")
		}
	})
	if !manager.GetCache().WaitForCacheSync(ctx) {
		t.Fatal("cache did not sync")
	}
	direct, err := client.New(config, client.Options{Scheme: scheme})
	if err != nil {
		t.Fatal(err)
	}
	for _, namespace := range []string{"liqo", "tenant"} {
		object := &corev1.Namespace{ObjectMeta: metav1.ObjectMeta{Name: namespace}}
		if namespace == "tenant" {
			object.Labels = map[string]string{consts.TenantNamespaceLabel: "true"}
			object.Annotations = map[string]string{consts.ZenohConfigSourceAnnotation: "liqo/zenoh-config"}
		}
		if err = direct.Create(ctx, object); err != nil {
			t.Fatal(err)
		}
	}
	source := &corev1.Secret{ObjectMeta: metav1.ObjectMeta{Name: "zenoh-config", Namespace: "liqo"}, Type: corev1.SecretTypeOpaque, Data: map[string][]byte{"config.json5": []byte("{}"), "tls.crt": []byte("old"), "obsolete.pem": []byte("remove-on-rotation")}}
	if err = direct.Create(ctx, source); err != nil {
		t.Fatal(err)
	}
	copy := source.DeepCopy()
	copy.ResourceVersion = ""
	copy.UID = ""
	copy.Namespace = "tenant"
	copy.Labels = map[string]string{consts.ZenohConfigManagedLabel: "true"}
	copy.Annotations = map[string]string{consts.ZenohConfigSourceAnnotation: "liqo/zenoh-config"}
	if err = direct.Create(ctx, copy); err != nil {
		t.Fatal(err)
	}
	access := &liqov1.RemoteAPIAccess{ObjectMeta: metav1.ObjectMeta{Name: "remote", Namespace: "liqo"}, Spec: liqov1.RemoteAPIAccessSpec{RemoteClusterID: "remote"}}
	if err = direct.Create(ctx, access); err != nil {
		t.Fatal(err)
	}
	wait := func(description string, condition func() bool) {
		t.Helper()
		deadline := time.Now().Add(15 * time.Second)
		for time.Now().Before(deadline) {
			if condition() {
				return
			}
			time.Sleep(50 * time.Millisecond)
		}
		t.Fatal("timed out: " + description)
	}
	checksums := func() map[string]string {
		result := map[string]string{}
		for _, name := range []string{backendName, listenerNamePrefix + "remote"} {
			var deployment appsv1.Deployment
			if direct.Get(ctx, client.ObjectKey{Namespace: "liqo", Name: name}, &deployment) != nil {
				return nil
			}
			result[name] = deployment.Spec.Template.Annotations[consts.ZenohConfigChecksumAnnotation]
		}
		return result
	}
	wait("initial bridge deployments", func() bool {
		values := checksums()
		return len(values) == 2 && values[backendName] != "" && values[listenerNamePrefix+"remote"] != ""
	})
	before := checksums()
	if err = direct.Get(ctx, client.ObjectKeyFromObject(source), source); err != nil {
		t.Fatal(err)
	}
	source.Data = map[string][]byte{"config.json5": []byte("{}"), "tls.crt": []byte("new"), "tls.key": []byte("new-key")}
	if err = direct.Update(ctx, source); err != nil {
		t.Fatal(err)
	}
	wait("source update synchronizes copy and changes both Pod templates", func() bool {
		var current corev1.Secret
		if direct.Get(ctx, client.ObjectKeyFromObject(copy), &current) != nil || !reflect.DeepEqual(current.Data, source.Data) {
			return false
		}
		after := checksums()
		return len(after) == 2 && after[backendName] != before[backendName] && after[listenerNamePrefix+"remote"] != before[listenerNamePrefix+"remote"]
	})
	stable := checksums()
	if err = direct.Get(ctx, client.ObjectKeyFromObject(source), source); err != nil {
		t.Fatal(err)
	}
	source.Annotations = map[string]string{"metadata-only": "change"}
	if err = direct.Update(ctx, source); err != nil {
		t.Fatal(err)
	}
	deadline := time.Now().Add(2 * time.Second)
	for time.Now().Before(deadline) {
		if !reflect.DeepEqual(checksums(), stable) {
			t.Fatal("metadata change restarted a bridge")
		}
		time.Sleep(50 * time.Millisecond)
	}
}
