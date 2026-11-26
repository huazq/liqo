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

package wireguard

import (
	"context"
	"testing"

	appsv1 "k8s.io/api/apps/v1"
	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/types"
	"k8s.io/client-go/tools/record"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/client/fake"

	networkingv1beta1 "github.com/liqotech/liqo/apis/networking/v1beta1"
	"github.com/liqotech/liqo/pkg/consts"
	"github.com/liqotech/liqo/pkg/gateway"
)

func TestZenohConfigurationReloadsGatewayPods(t *testing.T) {
	for _, mode := range []gateway.Mode{gateway.ModeClient, gateway.ModeServer} {
		t.Run(string(mode), func(t *testing.T) {
			ctx := context.Background()
			scheme := runtime.NewScheme()
			_ = corev1.AddToScheme(scheme)
			_ = appsv1.AddToScheme(scheme)
			_ = networkingv1beta1.AddToScheme(scheme)
			secret := &corev1.Secret{ObjectMeta: metav1.ObjectMeta{Name: "zenoh-config", Namespace: "tenant", Labels: map[string]string{consts.ZenohConfigManagedLabel: "true"}, Annotations: map[string]string{consts.ZenohConfigSourceAnnotation: "liqo/zenoh-config"}}, Data: map[string][]byte{"tls.crt": []byte("old")}}
			template := networkingv1beta1.DeploymentTemplate{Spec: appsv1.DeploymentSpec{Selector: &metav1.LabelSelector{MatchLabels: map[string]string{"app": "gateway"}}, Template: corev1.PodTemplateSpec{ObjectMeta: metav1.ObjectMeta{Labels: map[string]string{"app": "gateway"}, Annotations: map[string]string{"keep": "annotation"}}, Spec: corev1.PodSpec{Containers: []corev1.Container{{Name: "zenoh-bridge", Image: "example/bridge:test"}}, Volumes: []corev1.Volume{{Name: "zenoh-config", VolumeSource: corev1.VolumeSource{Secret: &corev1.SecretVolumeSource{SecretName: "zenoh-config"}}}}}}}}
			clientGateway := &networkingv1beta1.WgGatewayClient{ObjectMeta: metav1.ObjectMeta{Name: "gateway", Namespace: "tenant", UID: types.UID("client-uid")}, Spec: networkingv1beta1.WgGatewayClientSpec{Deployment: template}, Status: networkingv1beta1.WgGatewayClientStatus{SecretRef: &corev1.ObjectReference{Name: "keys"}}}
			serverGateway := &networkingv1beta1.WgGatewayServer{ObjectMeta: metav1.ObjectMeta{Name: "gateway", Namespace: "tenant", UID: types.UID("server-uid")}, Spec: networkingv1beta1.WgGatewayServerSpec{Deployment: template}, Status: networkingv1beta1.WgGatewayServerStatus{SecretRef: &corev1.ObjectReference{Name: "keys"}}}
			var owner client.Object = clientGateway
			if mode == gateway.ModeServer {
				owner = serverGateway
			}
			cl := fake.NewClientBuilder().WithScheme(scheme).WithObjects(secret, owner).Build()
			key := types.NamespacedName{Namespace: "tenant", Name: "gw-gateway"}
			ensure := func() *appsv1.Deployment {
				t.Helper()
				var d *appsv1.Deployment
				var err error
				if mode == gateway.ModeClient {
					r := NewWgGatewayClientReconciler(cl, scheme, record.NewFakeRecorder(10), "role")
					d, err = r.ensureDeployment(ctx, clientGateway, key)
				} else {
					r := NewWgGatewayServerReconciler(cl, scheme, record.NewFakeRecorder(10), "role")
					d, err = r.ensureDeployment(ctx, serverGateway, key)
				}
				if err != nil {
					t.Fatal(err)
				}
				return d
			}
			checksum := ensure().Spec.Template.Annotations[consts.ZenohConfigChecksumAnnotation]
			if checksum == "" {
				t.Fatal("configuration has no rollout checksum")
			}
			if clientGateway.Spec.Deployment.Spec.Template.Annotations[consts.ZenohConfigChecksumAnnotation] != "" || serverGateway.Spec.Deployment.Spec.Template.Annotations[consts.ZenohConfigChecksumAnnotation] != "" {
				t.Fatal("rollout checksum mutated the input gateway template")
			}
			secret.Labels["metadata-only"] = "update"
			if err := cl.Update(ctx, secret); err != nil {
				t.Fatal(err)
			}
			if ensure().Spec.Template.Annotations[consts.ZenohConfigChecksumAnnotation] != checksum {
				t.Fatal("metadata-only change restarted gateway")
			}
			requests := zenohConfigSecretEnqueuer(cl, mode)(ctx, secret)
			if len(requests) != 1 || requests[0].NamespacedName != client.ObjectKeyFromObject(owner) {
				t.Fatalf("configuration update did not enqueue its gateway: %v", requests)
			}
			secret.Data["tls.crt"] = []byte("new")
			if err := cl.Update(ctx, secret); err != nil {
				t.Fatal(err)
			}
			changed := ensure()
			if changed.Spec.Template.Annotations[consts.ZenohConfigChecksumAnnotation] == checksum {
				t.Fatal("changed credentials did not restart gateway")
			}
			if changed.Spec.Template.Annotations["keep"] != "annotation" {
				t.Fatal("unrelated Pod annotation was lost")
			}
			delete(secret.Labels, consts.ZenohConfigManagedLabel)
			if requests := zenohConfigSecretEnqueuer(cl, mode)(ctx, secret); len(requests) != 0 {
				t.Fatal("unmanaged secret enqueued gateway")
			}
		})
	}
}
