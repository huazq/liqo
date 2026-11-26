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
	"errors"
	"fmt"
	"time"

	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/api/equality"
	"k8s.io/apimachinery/pkg/types"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/builder"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/predicate"

	"github.com/liqotech/liqo/pkg/consts"
	zenohconfig "github.com/liqotech/liqo/pkg/controlplane/zenoh"
)

// ZenohConfigSecretReconciler synchronizes explicitly registered tenant copies.
// Namespace authorization is separate from Secret labels so a Secret writer
// cannot request the cluster's Zenoh credentials in an arbitrary namespace.
type ZenohConfigSecretReconciler struct {
	client.Client
	LiqoNamespace    string
	ConfigSecretName string
}

// +kubebuilder:rbac:groups="",resources=secrets,verbs=get;list;watch;update;patch
// +kubebuilder:rbac:groups="",resources=namespaces,verbs=get;list;watch

// Reconcile copies data and type without modifying tenant-specific metadata.
func (r *ZenohConfigSecretReconciler) Reconcile(ctx context.Context, req ctrl.Request) (ctrl.Result, error) {
	sourceKey := types.NamespacedName{Namespace: r.LiqoNamespace, Name: r.ConfigSecretName}
	var source corev1.Secret
	if err := r.Get(ctx, sourceKey, &source); err != nil {
		return ctrl.Result{}, client.IgnoreNotFound(err)
	}
	var copies corev1.SecretList
	if req.NamespacedName == sourceKey {
		if err := r.List(ctx, &copies, client.MatchingLabels{consts.ZenohConfigManagedLabel: "true"}); err != nil {
			return ctrl.Result{}, err
		}
	} else {
		var copy corev1.Secret
		if err := r.Get(ctx, req.NamespacedName, &copy); err != nil {
			return ctrl.Result{}, client.IgnoreNotFound(err)
		}
		copies.Items = []corev1.Secret{copy}
	}
	var failures []error
	for i := range copies.Items {
		copy := &copies.Items[i]
		if copy.Namespace == r.LiqoNamespace || !zenohconfig.IsManagedConfigSecret(copy) ||
			copy.Annotations[consts.ZenohConfigSourceAnnotation] != sourceKey.String() {
			continue
		}
		if err := r.syncCopy(ctx, &source, copy); err != nil {
			failures = append(failures, err)
		}
	}
	return ctrl.Result{RequeueAfter: time.Minute}, errors.Join(failures...)
}

func (r *ZenohConfigSecretReconciler) syncCopy(ctx context.Context, source, copy *corev1.Secret) error {
	var namespace corev1.Namespace
	if err := r.Get(ctx, types.NamespacedName{Name: copy.Namespace}, &namespace); err != nil {
		return client.IgnoreNotFound(err)
	}
	if !namespace.DeletionTimestamp.IsZero() || namespace.Labels[consts.TenantNamespaceLabel] != "true" ||
		namespace.Annotations[consts.ZenohConfigSourceAnnotation] != client.ObjectKeyFromObject(source).String() {
		return nil
	}
	if source.Type == copy.Type && equality.Semantic.DeepEqual(source.Data, copy.Data) {
		return nil
	}
	if copy.Immutable != nil && *copy.Immutable {
		return fmt.Errorf("managed Zenoh configuration Secret %s/%s is immutable", copy.Namespace, copy.Name)
	}
	before := copy.DeepCopy()
	copy.Data = source.DeepCopy().Data
	copy.Type = source.Type
	if err := r.Patch(ctx, copy, client.MergeFrom(before)); err != nil {
		return fmt.Errorf("synchronizing Zenoh configuration Secret %s/%s: %w", copy.Namespace, copy.Name, err)
	}
	return nil
}

// SetupWithManager watches both the source and registered copies for updates or drift.
func (r *ZenohConfigSecretReconciler) SetupWithManager(mgr ctrl.Manager) error {
	return ctrl.NewControllerManagedBy(mgr).Named("zenoh-config-secret").
		For(&corev1.Secret{}, builder.WithPredicates(predicate.NewPredicateFuncs(func(object client.Object) bool {
			return object.GetNamespace() == r.LiqoNamespace && object.GetName() == r.ConfigSecretName ||
				zenohconfig.IsManagedConfigSecret(object) && object.GetAnnotations()[consts.ZenohConfigSourceAnnotation] ==
					r.LiqoNamespace+"/"+r.ConfigSecretName
		}))).
		Complete(r)
}
