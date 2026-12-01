// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// All Rights Reserved.
//
// SPDX-License-Identifier: Apache-2.0

import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import OrchestrationCenter from './index.jsx';

const apiMocks = vi.hoisted(() => ({
    getAgentCards: vi.fn(),
    getWorkflow: vi.fn(),
    getWorkflowById: vi.fn(),
    getWorkflowBpmn: vi.fn(),
    handlePlan: vi.fn(),
    parsePdf: vi.fn(),
    generateWorkflowFromIntent: vi.fn(),
    delWorkflowById: vi.fn(),
    getTemplates: vi.fn(),
    importTemplate: vi.fn(),
    listSolutionPackages: vi.fn(),
    deleteSolutionPackage: vi.fn(),
    getSolutionPackage: vi.fn(),
}));

vi.mock('@/service/api.js', () => apiMocks);

vi.mock('react-i18next', () => ({
    useTranslation: () => ({ t: (key) => key, i18n: { language: 'en', changeLanguage: vi.fn() } }),
}));

vi.mock('../orchestration_center/workflow/index.jsx', () => ({ default: () => <div data-testid="unified-workflow" /> }));
vi.mock('@/components/sandbox/SandboxDialog.jsx', () => ({ default: () => <div data-testid="sandbox-dialog" /> }));

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

const flush = async () => { await act(async () => {}); };

describe('builder mode SPG import navigation', () => {
    let container;
    let root;

    beforeEach(() => {
        vi.clearAllMocks();
        apiMocks.getWorkflow.mockResolvedValue({ status: 'success', data: [] });
        apiMocks.getTemplates.mockResolvedValue({ status: 'success', data: [] });
        apiMocks.getAgentCards.mockResolvedValue([]);
        apiMocks.listSolutionPackages.mockResolvedValue([]);
        container = document.createElement('div');
        document.body.appendChild(container);
        root = createRoot(container);
    });

    afterEach(() => {
        act(() => root.unmount());
        container.remove();
    });

    it('lands on the welcome cards in build mode', async () => {
        const errors = [];
        const spy = vi.spyOn(console, 'error').mockImplementation((...args) => errors.push(args));
        act(() => root.render(<OrchestrationCenter isDark={false} mode="build" />));
        await flush();
        expect(container.textContent).toContain('orchestration.method_import');
        expect(errors.filter(e => String(e[0]).includes('error')).length).toBe(0);
        spy.mockRestore();
    });

    it('returns from a workflow detail to Manage Workflows and then back to the welcome cards', async () => {
        apiMocks.getWorkflow.mockResolvedValue({ status: 'success', data: [{ workflow_id: 'wf', name: 'Workflow' }] });
        let resolveDetail;
        apiMocks.getWorkflowById.mockReturnValueOnce(new Promise(resolve => { resolveDetail = resolve; }));
        await act(async () => root.render(<OrchestrationCenter isDark={false} />));
        const click = async key => act(async () => [...container.querySelectorAll('button')]
            .find(button => button.textContent.includes(key)).click());

        await click('orchestration.manage_workflow');
        await click('orchestration.view_action');
        await click('orchestration.back_to_list');
        expect(container.querySelector('table')).not.toBeNull();
        await click('orchestration.back_to_options');
        await act(async () => resolveDetail({ status: 'success', data: { id: 'wf', name: 'Workflow', steps: [] } }));
        expect(container.querySelector('table')).toBeNull();
        expect(container.textContent).toContain('orchestration.manage_workflow');
    });

    it('filters Manage Workflows by list binding and search without opening workflow details', async () => {
        apiMocks.getWorkflow.mockResolvedValue({ status: 'success', data: [
            { workflow_id: 'role', name: 'Role workflow', binding: 'role' },
            { workflow_id: 'instance', name: 'Instance workflow', binding: 'instance' },
            { workflow_id: 'legacy', name: 'Legacy workflow' },
        ] });
        await act(async () => root.render(<OrchestrationCenter isDark={false} mode="manage" />));
        const select = container.querySelector('[aria-label="orchestration.bindingFilter"]');
        const rows = () => container.querySelector('tbody').textContent;
        const selectBinding = async value => act(async () => {
            select.value = value;
            select.dispatchEvent(new Event('change', { bubbles: true }));
        });

        expect(select.value).toBe('all');
        expect(container.querySelectorAll('tbody tr')).toHaveLength(3);
        await selectBinding('role');
        expect(rows()).toContain('Role workflow');
        expect(container.querySelectorAll('tbody tr')).toHaveLength(1);
        await selectBinding('instance');
        expect(rows()).toContain('Instance workflow');
        expect(rows()).toContain('Legacy workflow');
        expect(container.querySelectorAll('tbody tr')).toHaveLength(2);

        const search = container.querySelector('input[placeholder="orchestration.search"]');
        await act(async () => {
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(search, 'legacy');
            search.dispatchEvent(new Event('input', { bubbles: true }));
        });
        expect(rows()).toContain('Legacy workflow');
        expect(container.querySelectorAll('tbody tr')).toHaveLength(1);
        await selectBinding('role');
        expect(container.querySelectorAll('tbody tr')).toHaveLength(0);
        expect(container.textContent).toContain('orchestration.no_match_yet');
        expect(apiMocks.getWorkflowById).not.toHaveBeenCalled();
    });

    it('clicking the SPG import card renders the solution packages view (no blank page)', async () => {
        const errors = [];
        const spy = vi.spyOn(console, 'error').mockImplementation((...args) => errors.push(args));
        act(() => root.render(<OrchestrationCenter isDark={false} mode="build" />));
        await flush();

        const card = [...container.querySelectorAll('button')]
            .find(b => b.textContent.includes('orchestration.method_import'));
        expect(card, 'SPG import card should exist in builder welcome').toBeTruthy();
        act(() => card.click());
        await flush();

        // The table-era layout renders no header for the packages view; the
        // component itself must show the upload dropzone and package list UI.
        expect(container.textContent).toContain('orchestration.packages_upload_title');
        expect(container.textContent).toContain('orchestration.packages_list_title');
        expect(container.innerHTML.length).toBeGreaterThan(500);
        const realErrors = errors.filter(args => {
            const s = String(args[0] ?? '');
            return /error|Error|not defined|is not a function|cannot read/i.test(s);
        });
        expect(realErrors).toEqual([]);
        spy.mockRestore();
    });
});
