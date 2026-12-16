// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// SPDX-License-Identifier: Apache-2.0
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { expect, it } from 'vitest';
import { createInstance } from 'i18next';
import { I18nextProvider } from 'react-i18next';
import en from '@/locales/en.json';
import zh from '@/locales/zh.json';
import ExecutionTimeline from './index.jsx';
import { selectTimelineEvents } from '../a2atEvents';

async function createTranslations() {
    const i18n = createInstance();
    await i18n.init({
        lng: 'en', fallbackLng: false,
        resources: { en: { translation: en }, zh: { translation: zh } },
        interpolation: { escapeValue: false },
    });
    return i18n;
}

it('renders canonical latest attempt and failed step without an untruncated event log', async () => {
    const i18n = await createTranslations();
    const workflow = {
        name: 'Diagnostic flow',
        steps: [{ name: 'Diagnostics', subtasks: [{ description: 'Identify fault', agent: 'Worker' }] }],
    };
    const identity = { task_id: 'runtime-task', step_ref: 's0', task_ref: 's0/t0' };
    const latestAttempt = {
        ...identity, attempt: 2, outcome: 'succeeded',
        input_summary: 'Canonical request',
        result: { summary: 'Canonical conclusion', outputs: { result: 'Canonical output' } },
    };
    const observation = {
        status: 'failed',
        startedAt: '2026-11-24T03:00:00Z',
        completedAt: '2026-11-24T03:01:00Z',
        projectedThrough: '1042',
        stepHistory: [{
            step_ref: 's0', outcome: 'failed', started_at: '2026-11-24T03:00:00Z',
            completed_at: '2026-11-24T03:01:00Z',
        }],
        taskHistory: [{
            ...latestAttempt, attempts: { 1: { ...identity, attempt: 1, outcome: 'failed' }, 2: latestAttempt },
        }],
    };
    const events = [
        { type: 'task_response', seq: '1040', data: { ...identity, attempt: 1, outcome: 'failed', summary: 'Prior failure' } },
        { type: 'task_response', seq: '1042', data: { ...identity, attempt: 2, outcome: 'failed', summary: 'Conflicting result' } },
        { type: 'task_status_changed', seq: '1045', data: { ...identity, attempt: 2, summary: 'Beyond watermark' } },
    ];
    const container = document.createElement('div');
    const root = createRoot(container);
    globalThis.IS_REACT_ACT_ENVIRONMENT = true;
    try {
        await act(async () => root.render(
            <I18nextProvider i18n={i18n}>
                <ExecutionTimeline events={events} workflow={workflow} observation={observation} isRunning={false} />
            </I18nextProvider>
        ));
        expect(container.textContent).toContain('Diagnostics' + en.execution.status_failed);
        expect(container.textContent).toContain(i18n.t('execution.timeline.attempt', { attempt: 2, count: 2 }));
        expect(container.textContent).toContain('Canonical conclusion');
        expect(container.textContent).toContain(en.execution.timeline.businessRequest + 'Canonical request');
        expect(container.textContent).toContain(en.execution.timeline.businessResult + 'Canonical conclusion');
        expect(container.textContent).toContain('Canonical output');
        expect(container.textContent).not.toMatch(/Prior failure|Conflicting result|Beyond watermark/);
        await act(async () => i18n.changeLanguage('zh'));
        expect(container.textContent).toContain('Diagnostics' + zh.execution.status_failed);
        expect(container.textContent).toContain(zh.execution.timeline.businessRequest + 'Canonical request');
        expect(container.textContent).toContain(zh.execution.timeline.businessResult + 'Canonical conclusion');
        expect(container.textContent).toContain(i18n.t('execution.timeline.attempt', { attempt: 2, count: 2 }));
    } finally {
        await act(async () => root.unmount());
        delete globalThis.IS_REACT_ACT_ENVIRONMENT;
    }
});

it('keeps a failed step and its completed sibling distinct before and after replay', async () => {
    const i18n = await createTranslations();
    const events = [
        { type: 'start', timestamp: 0.5, data: { workflow: 'Two cities', steps: 2 } },
        { type: 'step_start', timestamp: 1, data: { step: 'City1' } },
        { type: 'agent_request', timestamp: 1.1, data: { agent: 'Worker1', step: 'City1' } },
        { type: 'step_start', timestamp: 2, data: { step: 'City2' } },
        { type: 'step_failed', timestamp: 3, data: { step: 'City2', error: 'worker unavailable' } },
        { type: 'step_complete', timestamp: 4, data: { step: 'City1' } },
        { type: 'error', timestamp: 5, data: { error: 'Workflow failed' } },
    ];
    const container = document.createElement('div');
    const root = createRoot(container);
    globalThis.IS_REACT_ACT_ENVIRONMENT = true;
    try {
        const render = async (frames, running) => {
            await act(async () => root.render(
                <I18nextProvider i18n={i18n}>
                    <ExecutionTimeline events={frames} isRunning={running} />
                </I18nextProvider>
            ));
            expect(container.textContent).toContain('Two cities');
            expect(container.textContent).toContain('City2' + i18n.t('execution.status_failed'));
            expect(container.textContent).toContain('worker unavailable');
        };
        const inProgress = events.slice(0, 5);
        await render(inProgress, true);
        expect(container.textContent).toContain('City1' + en.execution.running);
        await act(async () => i18n.changeLanguage('zh-CN'));
        expect(container.textContent).toContain('City1' + zh.execution.running);
        expect(container.textContent).toContain('City2' + zh.execution.status_failed);
        await render(events, false);
        expect(container.textContent).toContain('City1' + zh.execution.completed);
        await act(async () => i18n.changeLanguage('en'));
        await render(selectTimelineEvents(events), false);
        expect(container.textContent).toContain('City1' + en.execution.completed);
        expect(container.textContent).toContain(i18n.t('execution.timeline.progress', { completed: 1, total: 2 }));
        const bothFailed = [...inProgress,
            { type: 'step_failed', timestamp: 4, data: { step: 'City1', error: 'first worker failed' } },
            events.at(-1)];
        await render(selectTimelineEvents(bothFailed), false);
        expect(container.textContent).toContain('City1' + en.execution.status_failed);
        expect(container.textContent).toContain('first worker failed');
        expect(container.textContent).toContain(i18n.t('execution.timeline.failedSteps', { count: 2 }));
    } finally {
        await act(async () => root.unmount());
        delete globalThis.IS_REACT_ACT_ENVIRONMENT;
    }
});
