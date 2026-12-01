// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { beforeEach, afterEach, expect, it, vi } from 'vitest';
import OrchestrationCenter from './index.jsx';
import { generateWorkflowFromIntent, getAgentCards, generateSpgFromPdf } from '@/service/api.js';

const state = vi.hoisted(() => ({ packages: null, t: key => key }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: state.t }) }));
vi.mock('@/service/api.js', async importOriginal => {
    const actual = await importOriginal();
    return { ...Object.fromEntries(Object.keys(actual).map(key => [key, vi.fn().mockResolvedValue({ data: [] })])),
        getAgentCards: vi.fn().mockRejectedValue(new Error('Registry offline')),
    };
});
vi.mock('./workflow/index.jsx', () => ({ default: () => <div data-testid="workflow" /> }));
vi.mock('./packages/index.jsx', () => ({ default: props => { state.packages = props; return null; } }));

let root, container;
beforeEach(async () => {
    globalThis.IS_REACT_ACT_ENVIRONMENT = true;
    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);
    await act(async () => root.render(<OrchestrationCenter />));
});
afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
    vi.clearAllMocks();
});
const button = text => [...container.querySelectorAll('button')].find(item => item.textContent.trim() === text);
const click = async text => act(async () => button(text).click());
const writeIntent = async () => {
    await click('orchestration.method_ai');
    await act(async () => {
        const input = container.querySelector('textarea');
        Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(input, 'Analyze');
        input.dispatchEvent(new Event('input', { bubbles: true }));
    });
};

it('defaults new intent generation to role without consulting an offline registry', async () => {
    generateWorkflowFromIntent.mockResolvedValueOnce({ id: 'wf', name: 'Role', catalog_version: 'v1', steps: [] });
    expect(container.querySelector('select').value).toBe('role');
    await writeIntent();
    await click('orchestration.generate');
    expect(generateWorkflowFromIntent).toHaveBeenCalledWith('Analyze', undefined, { binding: 'role' });
    expect(getAgentCards).not.toHaveBeenCalled();
    expect(container.querySelector('[data-testid="workflow"]')).not.toBeNull();
});

it('shows structured errors without silently falling back and permits explicit instance mode', async () => {
    generateWorkflowFromIntent.mockRejectedValueOnce({ response: { data: { message: { code: 'NO_APPROVED_ROLE_SKILL', message: 'No approved skills' } } } });
    await writeIntent();
    await click('orchestration.generate');
    expect(container.querySelector('[role="alert"]').textContent).toContain('NO_APPROVED_ROLE_SKILL');
    expect(container.querySelector('select').value).toBe('role');
    await act(async () => {
        const select = container.querySelector('select');
        select.value = 'instance';
        select.dispatchEvent(new Event('change', { bubbles: true }));
    });
    generateWorkflowFromIntent.mockResolvedValueOnce({ id: 'wf', name: 'Instance', steps: [] });
    await click('orchestration.generate');
    expect(generateWorkflowFromIntent).toHaveBeenLastCalledWith('Analyze', undefined, { binding: 'instance' });
});

it.each(['role', 'instance'])('submits a PDF in %s mode using the single generation selector', async binding => {
    const file = new File(['pdf'], 'demo.pdf', { type: 'application/pdf' });
    generateSpgFromPdf.mockResolvedValueOnce({ id: 'wf', name: 'SPG', steps: [] });
    await click('orchestration.method_import');
    const selectors = container.querySelectorAll('select[aria-label="orchestration.generationMode"]');
    expect(selectors).toHaveLength(1);
    await act(async () => {
        const [select] = selectors;
        select.value = binding;
        select.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await act(async () => state.packages.onImportPdf(file));
    expect(getAgentCards).not.toHaveBeenCalled();
    expect(generateSpgFromPdf).toHaveBeenCalledExactlyOnceWith(file, binding);
});

it('shows catalog errors returned by the unified PDF endpoint', async () => {
    generateSpgFromPdf.mockRejectedValueOnce({
        response: { data: { message: { code: 'CATALOG_VERSION_UNAVAILABLE', message: 'Unavailable' } } },
    });
    await click('orchestration.method_import');
    await act(async () => state.packages.onImportPdf(new File(['pdf'], 'demo.pdf', { type: 'application/pdf' })));
    expect(generateSpgFromPdf).toHaveBeenCalledTimes(1);
    expect(container.querySelectorAll('[role="alert"]')).toHaveLength(1);
    expect(container.querySelector('[role="alert"]').textContent).toContain('CATALOG_VERSION_UNAVAILABLE');
});
