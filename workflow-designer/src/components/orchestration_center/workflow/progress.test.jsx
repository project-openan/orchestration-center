// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// All Rights Reserved.
//
// SPDX-License-Identifier: Apache-2.0
//
//    Licensed under the Apache License, Version 2.0 (the "License"); you may
//    not use this file except in compliance with the License. You may obtain
//    a copy of the License at
//
//         http://www.apache.org/licenses/LICENSE-2.0
//
//    Unless required by applicable law or agreed to in writing, software
//    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
//    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
//    License for the specific language governing permissions and limitations
//    under the License.
import { expect, test } from 'vitest';
import { transformWorkflowToReactFlow } from './utils/index.jsx';

test.each([
    ['AllSuccess', ['running', 'pending'], 'running'],
    ['AllSuccess', ['success', 'failed'], 'failed'],
    ['AllSuccess', ['success', 'cancelled'], 'cancelled'],
    ['AnySuccess', ['success', 'cancelled'], 'success'],
    ['AnySuccess', ['failed', 'running'], 'running'],
    ['AnySuccess', ['failed', 'failed'], 'failed'],
    ['AllSuccess', [], 'pending'],
])('%s projects %j as %s', (type, states, expected) => {
    const subtasks = states.map(status => ({ agent: 'worker', status }));
    const { nodes } = transformWorkflowToReactFlow({ steps: [{ name: 'step', type, subtasks, next: [] }] });
    expect(nodes.find(node => node.id === 'step').data.status).toBe(expected);
});
