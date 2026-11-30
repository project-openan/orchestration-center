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
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const capture = vi.hoisted(() => ({ sources: [], startArgs: [] }));

vi.mock('react-i18next', () => ({
    useTranslation: () => ({ t: key => key, i18n: { language: 'en' } }),
}));
vi.mock('@/service/api.js', async importOriginal => {
    const actual = await importOriginal();
    return {
        ...Object.fromEntries(Object.keys(actual).map(key => [key, vi.fn().mockResolvedValue({ status: 'success', data: [] })])),
        getWorkflow: vi.fn(),
        getAgentCards: vi.fn().mockResolvedValue({ data: [] }),
        getStartProcessStreamUrl: vi.fn((...args) => {
            capture.startArgs.push(args);
            return `/sse/${args[0]}`;
        }),
    };
});
vi.mock('../orchestration_center/workflow/index.jsx', () => ({ default: () => null }));
vi.mock('./execution_statistics/index.jsx', () => ({ default: () => null }));

import ExecutionCenter from './index.jsx';
import { getWorkflow, previewRoleExecution } from '@/service/api.js';

let root;
let container;
const scroll = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollTo');

const render = async () => act(async () => root.render(<ExecutionCenter isDark={false} />));
const flush = async () => act(async () => {});
const buttonWithText = text => [...container.querySelectorAll('button')]
    .find(button => button.textContent.trim() === text);
const typeInto = async (input, value) => {
    await act(async () => {
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, value);
        input.dispatchEvent(new Event('input', { bubbles: true }));
    });
};
// Match cards are the only cursor-pointer divs in the match tab.
const matchCards = () => [...container.querySelectorAll('div')]
    .filter(node => typeof node.className === 'string' && node.className.includes('cursor-pointer'));

describe('execution center exact search', () => {
    beforeEach(() => {
        globalThis.IS_REACT_ACT_ENVIRONMENT = true;
        container = document.createElement('div');
        document.body.append(container);
        root = createRoot(container);
        vi.stubGlobal('EventSource', class {
            static CLOSED = 2;

            constructor(url) {
                capture.sources.push(url);
                this.readyState = 1;
            }

            close() {
                this.readyState = 2;
            }
        });
        capture.sources.length = 0;
        capture.startArgs.length = 0;
        Object.defineProperty(HTMLElement.prototype, 'scrollTo', { configurable: true, value: vi.fn() });
    });

    afterEach(async () => {
        await act(async () => root.unmount());
        container.remove();
        vi.clearAllMocks();
        vi.unstubAllGlobals();
        if (scroll) Object.defineProperty(HTMLElement.prototype, 'scrollTo', scroll);
        else delete HTMLElement.prototype.scrollTo;
    });

    it('offers an execute action for the workflow an exact search selects', async () => {
        getWorkflow.mockResolvedValue({
            status: 'success',
            data: [
                { workflow_id: 'wf-a', name: 'alpha', tags: [] },
                { workflow_id: 'wf-b', name: 'beta', tags: [] },
            ],
        });

        await render();
        await act(async () => buttonWithText('execution.search_exact').click());
        await flush();

        const nameInput = container.querySelector('input[placeholder="execution.search_by_name"]');
        await typeInto(nameInput, 'a');
        // The exact filters are debounced before the search runs.
        await act(async () => {
            await new Promise(resolve => setTimeout(resolve, 400));
        });

        expect(matchCards()).toHaveLength(2);
        // Two matches: nothing is selected yet, so the action stays disabled.
        expect(buttonWithText('execution.execute').disabled).toBe(true);

        await act(async () => matchCards()[0].click());
        await flush();
        expect(buttonWithText('execution.execute').disabled).toBe(false);

        await act(async () => buttonWithText('execution.execute').click());
        await flush();

        // The stored snapshot is dispatched to the host the PSOP names, so no
        // target agent is passed with the execute request.
        expect(capture.sources).toEqual(['/sse/wf-a']);
        expect(capture.startArgs[0]).toEqual(['wf-a', '', 'en', undefined]);
    });

    it('routes a role workflow through the preview chain instead of dispatching it', async () => {
        getWorkflow.mockResolvedValue({
            status: 'success',
            data: [{ workflow_id: 'wf-role', name: 'role flow', tags: [], binding: 'role' }],
        });
        previewRoleExecution.mockResolvedValue({
            psop_id: 'wf-role', psop_name: 'role flow', template_fingerprint: 'a'.repeat(64),
            catalog_version: 'cat', config_version: 'cfg', policy_version: 'policy',
            execution_scope: 't/city/b', caller_id: 'fixture',
            units: [], issues: [], can_execute: true, resolution_fingerprint: 'b'.repeat(64),
        });

        await render();
        await act(async () => buttonWithText('execution.search_exact').click());
        await flush();
        const nameInput = container.querySelector('input[placeholder="execution.search_by_name"]');
        await typeInto(nameInput, 'role');
        await act(async () => {
            await new Promise(resolve => setTimeout(resolve, 400));
        });

        // One match is selected automatically, so the action is already enabled.
        expect(buttonWithText('execution.execute').disabled).toBe(false);
        await act(async () => buttonWithText('execution.execute').click());
        await flush();

        // Role workflows confirm their arrangement first; nothing is dispatched yet.
        expect(previewRoleExecution).toHaveBeenCalledWith({ psop_id: 'wf-role' });
        expect(capture.sources).toEqual([]);
    });
});
