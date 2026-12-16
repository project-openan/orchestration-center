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
import React, { useMemo, useState, useCallback } from 'react';
import { observedSteps, observationOutcome } from './observationProjection';
import ReactMarkdown from 'react-markdown';
import { useTranslation } from 'react-i18next';
import { errorStepNames, formatRoleResolution, formatWorkflowError } from '../workflowErrors.js';
import remarkGfm from 'remark-gfm';
import {
    CheckCircle2,
    XCircle,
    Loader,
    Clock,
    ChevronRight,
    ChevronDown,
    Bot,
    ArrowRight,
    ArrowLeft,
    MessageSquare,
    GitBranch,
    RotateCcw,
    FileText,
    Shield,
    Bell,
} from 'lucide-react';
import {
    getExtensionLabel,
    getNegotiationPayload,
    getRequestPayload,
    getResponsePayload,
} from '../a2atEvents';

/* ──────────────────────────────────────────────────────────────────
 * Event grouping logic (Phase 3.2: groupEventsByStep)
 * ────────────────────────────────────────────────────────────────── */

function groupEventsByStep(events, workflow) {
    const steps = new Map();
    let currentStep = null;

    // Build agent -> step mapping from task_request events so that
    // agent_request/agent_response (which lack a step field) can be
    // attributed to the correct step.
    const agentToStep = new Map();

   for (const event of events) {
       const stepName = event.data?.step;
       if (event.type === 'step_failed' || event.type === 'error' || event.type === 'dispatch_error') {
           // Error task IDs belong to the original PSOP namespace. An SDK ID,
           // agent name, or the most recently active step is not a mapping.
           const targets = event.type === 'step_failed' ? [stepName] : errorStepNames(workflow, event.data);
           if (event.type !== 'step_failed' && !event.data?.code && !event.data?.task_ids && stepName) {
               targets.push(stepName);
           }
           for (const name of new Set(targets)) {
               const target = steps.get(name);
               if (target) {
                   target.status = 'failed';
                   target.endTime = event.timestamp;
                   target.error = event.data;
               }
           }
           continue;
       }
       if (event.type === 'step_start') {
           currentStep = stepName;
           steps.set(stepName, {
               name: stepName,
               status: 'running',
               startTime: event.timestamp,
               endTime: null,
               interactions: [],
               route: null,
               output: null,
               error: null,
               isSelfLoop: false,
           });
       }
        // Track step from task_request: also register agent->step mapping
        else if (event.type === 'task_request' && stepName && event.data?.agent) {
            agentToStep.set(event.data.agent, stepName);
            if (steps.has(stepName)) currentStep = stepName;
        }
        // Track step from event data (handles parallel steps where
        // agent interactions arrive for earlier steps after later ones start)
        else if (stepName && steps.has(stepName)) {
            currentStep = stepName;
        }
        // For events without step field (agent_request, agent_response, etc.),
        // use the agent->step mapping to find the correct step
        else if (!stepName && event.data?.agent && agentToStep.has(event.data.agent)) {
            currentStep = agentToStep.get(event.data.agent);
        }
       if (!currentStep || !steps.has(currentStep)) continue;
       const step = steps.get(currentStep);

        switch (event.type) {
            case 'agent_request':
                step.interactions.push({
                    agent: event.data.agent,
                    request: event.data,
                    response: null,
                    negotiations: [],
                    timestamp: event.timestamp,
                });
                break;
            case 'agent_response': {
                const last = step.interactions.findLast(i => i.agent === event.data.agent && !i.response);
                if (last) last.response = event.data;
                break;
            }
            case 'negotiation_request':
            case 'negotiation_resolved':
            case 'negotiation_failed': {
                const interaction = step.interactions.findLast(i => i.agent === event.data.agent);
                if (interaction) {
                    interaction.negotiations.push(event);
                }
                break;
            }
            case 'authorization_request':
                step.interactions.push({
                    agent: event.data.agent,
                    request: { authorization: true, ...event.data },
                    response: null,
                    negotiations: [],
                    timestamp: event.timestamp,
                });
                break;
            case 'notification':
                step.interactions.push({
                    agent: event.data.agent,
                    request: { notification: true, ...event.data },
                    response: null,
                    negotiations: [],
                    timestamp: event.timestamp,
                });
                break;
            case 'route_decision':
                step.route = event.data;
                break;
            case 'task_response':
                if (stepName && (event.data?.output ?? event.data?.outputs) !== undefined) {
                    const taskDesc = event.data.task || '';
                    const output = event.data.output ?? event.data.outputs;
                    const normalizedOutput = Array.isArray(output) && output.length === 1
                        ? output[0]
                        : output;
                    const existing = step.output && typeof step.output === 'object' ? step.output : {};
                    existing[taskDesc || 'output'] = normalizedOutput;
                    step.output = existing;
                }
                break;
            case 'step_complete':
                step.status = 'completed';
                step.endTime = event.timestamp;
                if (event.data?.results && !step.output) {
                    step.output = event.data.results;
                }
                break;
            case 'task_status_changed':
                if (event.data?.result && stepName) {
                    step.output = event.data.result;
                }
                break;
        }
    }

    // Mark self-loop steps: only COMPLETED steps with 0 interactions.
    // Running steps may still be waiting for agent_request events to arrive,
    // so marking them as self-loop prematurely is wrong.
    for (const step of steps.values()) {
        if (step.interactions.length === 0 && step.status === 'completed') {
            step.isSelfLoop = true;
        }
    }

    return Array.from(steps.values());
}

/* ──────────────────────────────────────────────────────────────────
 * Step status visualization (Phase 3.6)
 * ────────────────────────────────────────────────────────────────── */

const inactiveStatus = { icon: Clock, color: 'text-zinc-400', dot: 'bg-zinc-300' };
const StepStatusMap = {
    pending: { ...inactiveStatus, label: 'execution.timeline.pending' },
    cancelled: { ...inactiveStatus, label: 'execution.timeline.cancelled' },
    skipped: { ...inactiveStatus, label: 'execution.timeline.skipped' },
    running: { icon: Loader, color: 'text-blue-500', dot: 'bg-blue-500 animate-pulse', label: 'execution.running' },
    completed: { icon: CheckCircle2, color: 'text-emerald-500', dot: 'bg-emerald-500', label: 'execution.completed' },
    failed: { icon: XCircle, color: 'text-rose-500', dot: 'bg-rose-500', label: 'execution.status_failed' },
};

function formatDuration(startTime, endTime) {
    if (!startTime) return '';
    const end = endTime || Date.now() / 1000;
    const secs = Math.max(0, Math.round(end - startTime));
    if (secs < 60) return `${secs}s`;
    return `${Math.floor(secs / 60)}m ${secs % 60}s`;
}

/* ──────────────────────────────────────────────────────────────────
 * MarkdownRenderer (react-markdown + remark-gfm)
 * ────────────────────────────────────────────────────────────────── */

const mdComponents = {
    h1: ({ children }) => <h1 className="text-lg font-bold text-zinc-800 dark:text-zinc-100 mt-4 mb-2">{children}</h1>,
    h2: ({ children }) => <h2 className="text-base font-bold text-zinc-800 dark:text-zinc-100 mt-4 mb-2">{children}</h2>,
    h3: ({ children }) => <h3 className="text-sm font-bold text-zinc-700 dark:text-zinc-200 mt-3 mb-1">{children}</h3>,
    p: ({ children }) => <p className="text-xs text-zinc-600 dark:text-zinc-400 leading-relaxed mb-1">{children}</p>,
    ul: ({ children }) => <ul className="list-disc pl-5 space-y-1 my-2">{children}</ul>,
    ol: ({ children }) => <ol className="list-decimal pl-5 space-y-1 my-2">{children}</ol>,
    li: ({ children }) => <li className="text-xs text-zinc-600 dark:text-zinc-400">{children}</li>,
    strong: ({ children }) => <strong className="font-bold text-zinc-800 dark:text-zinc-200">{children}</strong>,
    em: ({ children }) => <em className="italic">{children}</em>,
    code: ({ className, children }) => {
        const isBlock = className?.includes('language-');
        if (isBlock) return <code className="block bg-zinc-100 dark:bg-zinc-800 rounded p-2 text-[10px] font-mono text-zinc-700 dark:text-zinc-300 overflow-x-auto">{children}</code>;
        return <code className="bg-zinc-100 dark:bg-zinc-800 rounded px-1 py-0.5 text-[10px] font-mono text-zinc-700 dark:text-zinc-300">{children}</code>;
    },
    pre: ({ children }) => <pre className="bg-zinc-100 dark:bg-zinc-800 rounded-lg p-3 my-2 overflow-x-auto">{children}</pre>,
    table: ({ children }) => <table className="w-full text-[10px] border-collapse my-2">{children}</table>,
    thead: ({ children }) => <thead className="bg-zinc-100 dark:bg-zinc-800">{children}</thead>,
    th: ({ children }) => <th className="border border-zinc-200 dark:border-zinc-700 px-2 py-1 text-left font-semibold text-zinc-700 dark:text-zinc-300">{children}</th>,
    td: ({ children }) => <td className="border border-zinc-200 dark:border-zinc-700 px-2 py-1 text-zinc-600 dark:text-zinc-400">{children}</td>,
    a: ({ href, children }) => <a href={href} target="_blank" rel="noopener noreferrer" className="text-blue-500 hover:underline">{children}</a>,
    hr: () => <hr className="border-zinc-200 dark:border-zinc-700 my-3" />,
    blockquote: ({ children }) => <blockquote className="border-l-3 border-zinc-300 dark:border-zinc-600 pl-3 my-2 text-zinc-500 dark:text-zinc-400 italic">{children}</blockquote>,
};

const MarkdownRenderer = React.memo(({ text }) => {
    if (!text) return null;
    const normalized = String(text).replace(/\\n/g, '\n');
    return (
        <ReactMarkdown remarkPlugins={[remarkGfm]} components={mdComponents}>
            {normalized}
        </ReactMarkdown>
    );
});

/* ──────────────────────────────────────────────────────────────────
 * ProtocolCard - Request/Response card with improved readability
 * ────────────────────────────────────────────────────────────────── */

const ProtocolCard = React.memo(({ direction, data, timestamp, isDark }) => {
    const { t } = useTranslation();
    const [showText, setShowText] = useState(false);
    const [expanded, setExpanded] = useState(false);
    if (!data) return null;

    const isRequest = direction === 'request';
    const payload = isRequest ? getRequestPayload(data) : getResponsePayload(data);
    const raw = payload.content;
    const text = payload.text;
    const metadata = payload.metadata;
    const hasMetadata = Object.keys(metadata).length > 0;
    const hasA2atContent = payload.hasA2atContent;
    const state = data.state || data.task_state;
    const hasAuth = data.authorization;
    const hasNotif = data.notification;

    const icon = hasAuth ? <Shield size={12} className="text-amber-500" />
        : hasNotif ? <Bell size={12} className="text-purple-500" />
        : isRequest ? <ArrowRight size={12} className="text-blue-500" />
        : <ArrowLeft size={12} className="text-emerald-500" />;

    const label = hasAuth ? 'AUTH' : hasNotif ? 'NOTIF' : isRequest ? 'REQUEST' : 'RESPONSE';
    const bgClass = isRequest
        ? 'bg-blue-50/50 dark:bg-blue-950/20 border-blue-200 dark:border-blue-800'
        : 'bg-emerald-50/50 dark:bg-emerald-950/20 border-emerald-200 dark:border-emerald-800';
    const ts = timestamp ? new Date(timestamp * 1000).toLocaleTimeString('en-GB') : '';

    return (
        <div className={`rounded-lg border ${bgClass} overflow-hidden`}>
            {/* Card Header (clickable) */}
            <div
                className="flex items-center gap-2 px-3 py-2 border-b border-inherit bg-white/50 dark:bg-zinc-900/30 cursor-pointer select-none hover:bg-white/80 dark:hover:bg-zinc-900/50 transition-colors"
                onClick={() => setExpanded(!expanded)}
            >
                {icon}
                <span className="text-[10px] font-semibold text-zinc-600 dark:text-zinc-400">{label}</span>
                {ts && <span className="text-[10px] text-zinc-400 font-mono">{ts}</span>}
                {state && (
                    <span className={`text-[9px] font-medium px-1.5 py-0.5 rounded ${
                        state.includes('COMPLETED') ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-900/40 dark:text-emerald-300'
                        : state.includes('FAILED') ? 'bg-rose-100 text-rose-700 dark:bg-rose-900/40 dark:text-rose-300'
                        : 'bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-400'
                    }`}>
                        {state.replace('TASK_STATE_', '')}
                    </span>
                )}
                <span className="ml-auto text-zinc-400">
                    {expanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                </span>
            </div>

            {/* Expandable Content */}
            {expanded && (
                <>
                    {/* A2A-T Headers */}
                    {(() => {
                        const headerKeys = Object.keys(metadata).filter(k => k.includes('tmforum.org') || k.includes('a2aproject'));
                        if (headerKeys.length === 0) return null;
                        return (
                            <div className="px-3 py-2 border-b border-inherit bg-zinc-50/50 dark:bg-zinc-800/30">
                            <div className="text-[9px] font-semibold text-zinc-500 dark:text-zinc-400 mb-1">A2A-Extensions</div>
                                <div className="flex flex-wrap gap-1">
                                    {headerKeys.map((k, idx) => (
                                        <span key={idx} className="text-[9px] font-mono px-1.5 py-0.5 rounded bg-zinc-200 dark:bg-zinc-700 text-zinc-600 dark:text-zinc-300">
                                            {k.split('/').pop()}
                                        </span>
                                    ))}
                                </div>
                            </div>
                        );
                    })()}

                    {/* Metadata (primary, expanded by default) */}
                    {hasMetadata && (
                        <div className="px-3 py-2 bg-white/60 dark:bg-zinc-900/40 overflow-y-auto custom-scrollbar">
                            <div className="space-y-2">
                                {Object.entries(metadata).map(([key, val], idx) => (
                                    <div key={idx} className="text-[10px]">
                                        <span className="font-semibold text-zinc-600 dark:text-zinc-400 break-all">{getExtensionLabel(key)}:</span>
                                        <div className="ml-2 mt-0.5">
                                            <MarkdownRenderer text={typeof val === 'string' ? val : JSON.stringify(val, null, 2)} />
                                        </div>
                                    </div>
                                ))}
                            </div>
                        </div>
                    )}

                    {/* Text Part (secondary, collapsed by default) */}
                    {text && !hasA2atContent && (
                        <div className="px-3 py-2 border-t border-inherit bg-zinc-50/30 dark:bg-zinc-800/20">
                            <button
                                onClick={(e) => { e.stopPropagation(); setShowText(!showText); }}
                                className="flex items-center gap-1 text-[10px] font-medium text-zinc-500 hover:text-zinc-700 dark:text-zinc-400 dark:hover:text-zinc-200 transition-colors"
                            >
                                {showText ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
                                {t('execution.timeline.textPart')}
                            </button>
                            {showText && (
                                <div className="mt-2 overflow-y-auto custom-scrollbar">
                                    <MarkdownRenderer text={text} />
                                </div>
                            )}
                        </div>
                    )}
                </>
            )}
        </div>
    );
});

/* ──────────────────────────────────────────────────────────────────
 * AgentInteraction - Agent call card with improved layout
 * ────────────────────────────────────────────────────────────────── */

const AgentInteraction = React.memo(({ interaction, isDark }) => {
    const { t } = useTranslation();
    const agent = interaction.agent || t('execution.unknown_status');
    const [negExpanded, setNegExpanded] = useState(false);
    return (
        <div className="rounded-lg border border-zinc-200 dark:border-zinc-700 bg-zinc-50/50 dark:bg-zinc-800/30 overflow-hidden">
            {/* Agent Header */}
            <div className="flex items-center gap-2.5 px-3 py-2 border-b border-zinc-200 dark:border-zinc-700 bg-white/50 dark:bg-zinc-900/30">
                <div className="w-6 h-6 rounded-lg bg-gradient-to-br from-blue-400 to-indigo-500 flex items-center justify-center shrink-0">
                    <Bot size={12} className="text-white" />
                </div>
                <span className="text-xs font-semibold text-zinc-700 dark:text-zinc-200 truncate">{agent}</span>
            </div>

            {/* Interaction Content */}
            <div className="p-3 space-y-2">
                {interaction.request && (
                    <ProtocolCard direction="request" data={interaction} timestamp={interaction.timestamp} isDark={isDark} />
                )}
                {interaction.response && (
                    <ProtocolCard direction="response" data={interaction} timestamp={interaction.timestamp} isDark={isDark} />
                )}
                {interaction.negotiations && interaction.negotiations.length > 0 && (
                    <div className="rounded-lg border border-amber-200 dark:border-amber-800 bg-amber-50/50 dark:bg-amber-950/20 p-3">
                        <div
                            className="flex items-center gap-1.5 text-[10px] font-semibold text-amber-600 dark:text-amber-400 cursor-pointer select-none"
                            onClick={() => setNegExpanded(!negExpanded)}
                        >
                            <MessageSquare size={11} />
                            {t('execution.timeline.negotiation', { count: interaction.negotiations.length })}
                            <span className="ml-auto text-amber-400">
                                {negExpanded ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
                            </span>
                        </div>
                        {negExpanded && (
                            <div className="space-y-3 mt-2">
                                {interaction.negotiations.map((neg, idx) => {
                                    const label = neg.type.replace('negotiation_', '');
                                    const negotiation = getNegotiationPayload(neg);
                                    const content = negotiation.text;
                                    const labelColor = label === 'request' ? 'text-blue-600 dark:text-blue-400'
                                        : label === 'resolved' ? 'text-emerald-600 dark:text-emerald-400'
                                        : label === 'failed' ? 'text-rose-600 dark:text-rose-400'
                                        : 'text-amber-600 dark:text-amber-400';
                                    const borderColor = label === 'request' ? 'border-blue-300 dark:border-blue-700'
                                        : label === 'resolved' ? 'border-emerald-300 dark:border-emerald-700'
                                        : label === 'failed' ? 'border-rose-300 dark:border-rose-700'
                                        : 'border-amber-300 dark:border-amber-700';
                                    return (
                                        <div key={idx} className={`pl-3 border-l-2 ${borderColor}`}>
                                            <div className={`text-[10px] font-bold uppercase mb-1 ${labelColor}`}>{label}</div>
                                            <div className="overflow-y-auto custom-scrollbar">
                                                {content ? (
                                                    <MarkdownRenderer text={content} />
                                                ) : (
                                                    <span className="text-[10px] italic text-zinc-400">{t('execution.timeline.noNegotiation')}</span>
                                                )}
                                                {Object.entries(negotiation.metadata).length > 0 && (
                                                    <div className="mt-2 space-y-1">
                                                        {Object.entries(negotiation.metadata).map(([key, value], metaIdx) => (
                                                            <div key={metaIdx} className="text-[10px]">
                                                                <span className="font-semibold text-zinc-500 dark:text-zinc-400 break-all">
                                                                    {getExtensionLabel(key)}:
                                                                </span>
                                                                <div className="ml-2 mt-0.5">
                                                                    <MarkdownRenderer text={typeof value === 'string' ? value : JSON.stringify(value, null, 2)} />
                                                                </div>
                                                            </div>
                                                        ))}
                                                    </div>
                                                )}
                                            </div>
                                        </div>
                                    );
                                })}
                            </div>
                        )}
                    </div>
                )}
            </div>
        </div>
    );
});

/* ──────────────────────────────────────────────────────────────────
 * SelfLoopCard (Phase 3.4)
 * ────────────────────────────────────────────────────────────────── */

const SelfLoopCard = React.memo(({ step, isDark }) => {
    const { t } = useTranslation();
    const [expanded, setExpanded] = useState(false);
    const renderOutput = () => {
        if (!step.output) return null;
        if (typeof step.output === 'string') {
            return <MarkdownRenderer text={step.output} />;
        }
        return Object.entries(step.output).map(([taskDesc, output], idx) => (
            <div key={idx} className="mb-3 last:mb-0">
                <div className="text-[10px] font-semibold text-purple-600 dark:text-purple-400 mb-1">{taskDesc}</div>
                <MarkdownRenderer text={typeof output === 'string' ? output : JSON.stringify(output, null, 2)} />
            </div>
        ));
    };
    return (
        <div className="flex flex-col gap-2 pl-3 border-l-2 border-purple-300 dark:border-purple-700 ml-2">
            <div
                className="flex items-center gap-2 cursor-pointer select-none"
                onClick={() => step.output && setExpanded(!expanded)}
            >
                <div className="w-6 h-6 rounded-full bg-gradient-to-br from-purple-400 to-pink-500 flex items-center justify-center shrink-0">
                    <RotateCcw size={12} className="text-white" />
                </div>
                <span className="text-xs font-bold text-purple-600 dark:text-purple-400">{t('execution.timeline.selfLoop')}</span>
                {step.output && (
                    <span className="ml-auto text-purple-400">
                        {expanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                    </span>
                )}
            </div>
            {expanded && step.output && (
                <div className="rounded-lg bg-purple-50/50 dark:bg-purple-950/20 border border-purple-200 dark:border-purple-900 p-3 overflow-y-auto custom-scrollbar">
                    {renderOutput()}
                </div>
            )}
            {step.status === 'running' && !step.output && (
                <div className="flex items-center gap-2 text-xs text-purple-500">
                    <Loader size={12} className="animate-spin" />
                    <span>{t('execution.timeline.processing')}</span>
                </div>
            )}
        </div>
    );
});

/* ──────────────────────────────────────────────────────────────────
 * RouteDecisionCard (Phase 3.6 inner)
 * ────────────────────────────────────────────────────────────────── */

const RouteDecisionCard = React.memo(({ data }) => {
    const { t } = useTranslation();
    if (!data) return null;
    return (
        <div className="flex items-center gap-2 rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50/50 dark:bg-zinc-900/40 p-2 ml-4">
            <GitBranch size={14} className="text-zinc-500" />
            <span className="text-[10px] font-bold text-zinc-600 dark:text-zinc-400">
                {t('execution.timeline.route')} <span className="text-zinc-800 dark:text-zinc-200">{data.step || ''}</span>
                <ChevronRight size={10} className="inline mx-1" />
                <span className="text-blue-600 dark:text-blue-400">{data.next || data.next_step || ''}</span>
            </span>
            {data.reason && <span className="text-[10px] text-zinc-400 ml-2">{data.reason}</span>}
        </div>
    );
});

/* ──────────────────────────────────────────────────────────────────
 * StepPhase - Step container with improved visual hierarchy
 * ────────────────────────────────────────────────────────────────── */

const ObservedTaskCard = React.memo(({ task }) => {
    const { t } = useTranslation();
    const status = StepStatusMap[task.status] || StepStatusMap.pending;
    return (
        <div className="space-y-2 rounded-lg border border-zinc-200 dark:border-zinc-700 p-3">
            <div className="flex items-center justify-between gap-3 text-xs">
                <span className="font-medium">{task.description ?? task.taskRef}</span>
                <span className={status.color}>{t(status.label)}</span>
            </div>
            <div className="text-xs text-zinc-500">{task.agent} · {t('execution.timeline.attempt', { attempt: task.attempt, count: task.attemptCount })}</div>
            {task.inputSummary && (
                <div><div className="text-xs font-semibold text-zinc-500">{t('execution.timeline.businessRequest')}</div><MarkdownRenderer text={task.inputSummary} /></div>
            )}
            {task.content && (
                <div><div className="text-xs font-semibold text-zinc-500">{t('execution.timeline.businessResult')}</div><MarkdownRenderer text={task.content} /></div>
            )}
            {task.progress.filter(item => !task.content.includes(item)).map(item => <MarkdownRenderer key={item} text={item} />)}
            {task.outputs && Object.keys(task.outputs).length > 0 && (
                <pre className="overflow-auto text-xs whitespace-pre-wrap">{JSON.stringify(task.outputs, null, 2)}</pre>
            )}
            {task.error && <p className="text-xs text-rose-600">{task.error.message || task.error.code}</p>}
        </div>
    );
});

const StepPhase = React.memo(({ step, isDark }) => {
    const { t } = useTranslation();
    const statusInfo = StepStatusMap[step.status] || StepStatusMap.pending;
    const StatusIcon = statusInfo.icon;
    const duration = formatDuration(step.startTime, step.endTime);
    const [collapsed, setCollapsed] = useState(step.status === 'completed');

    const interactionCount = step.interactions.length;
    const hasContent = step.isSelfLoop || interactionCount > 0 || step.tasks?.length || step.route || step.output || step.error;

    return (
        <div className="rounded-xl border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900/50 overflow-hidden">
            {/* Step Header (clickable) */}
            <div
                className={`px-4 py-3 cursor-pointer select-none transition-colors hover:bg-zinc-50 dark:hover:bg-zinc-800/50 ${
                    step.status === 'running' ? 'bg-blue-50/50 dark:bg-blue-950/20' :
                    step.status === 'completed' ? 'bg-emerald-50/30 dark:bg-emerald-950/10' :
                    step.status === 'failed' ? 'bg-rose-50/30 dark:bg-rose-950/10' :
                    'bg-zinc-50 dark:bg-zinc-800/30'
                } ${!collapsed ? 'border-b border-zinc-100 dark:border-zinc-800' : ''}`}
                onClick={() => hasContent && setCollapsed(!collapsed)}
            >
                <div className="flex items-center gap-2.5">
                    <div className={`w-7 h-7 rounded-lg flex items-center justify-center ${
                        step.status === 'running' ? 'bg-blue-100 dark:bg-blue-900/40' :
                        step.status === 'completed' ? 'bg-emerald-100 dark:bg-emerald-900/40' :
                        step.status === 'failed' ? 'bg-rose-100 dark:bg-rose-900/40' :
                        'bg-zinc-100 dark:bg-zinc-800'
                    }`}>
                        <StatusIcon size={14} className={statusInfo.color + (step.status === 'running' ? ' animate-spin' : '')} />
                    </div>
                    <div className="flex-1 min-w-0">
                        <div className="flex items-center gap-2">
                            <span className="text-sm font-semibold text-zinc-900 dark:text-white truncate">{step.name}</span>
                            {step.isSelfLoop && (
                                <span className="text-[9px] font-medium px-1.5 py-0.5 rounded bg-purple-100 text-purple-600 dark:bg-purple-900/40 dark:text-purple-300">
                                    SELF-LOOP
                                </span>
                            )}
                        </div>
                        <div className="flex items-center gap-2 mt-0.5">
                            <span className={`text-[10px] font-medium ${statusInfo.color}`}>
                                {t(statusInfo.label)}
                            </span>
                            {duration && <span className="text-[10px] text-zinc-400">· {duration}</span>}
                            {interactionCount > 0 && <span className="text-[10px] text-zinc-400">· {t('execution.timeline.interactions', { count: interactionCount })}</span>}
                        </div>
                    </div>
                    {hasContent && (
                        <div className="text-zinc-400 transition-transform duration-200">
                            {collapsed ? <ChevronRight size={16} /> : <ChevronDown size={16} />}
                        </div>
                    )}
                </div>
            </div>

            {/* Step Content (collapsible) */}
            {!collapsed && (
                <div className="p-4 space-y-3">
                    {step.tasks?.map(task => <ObservedTaskCard key={task.key} task={task} />)}
                    {step.isSelfLoop ? (
                        <SelfLoopCard step={step} isDark={isDark} />
                    ) : (
                        step.interactions.map((interaction, idx) => (
                            <AgentInteraction key={idx} interaction={interaction} isDark={isDark} />
                        ))
                    )}
                    {step.route && <RouteDecisionCard data={step.route} />}

                    {step.error && (
                        <div className="rounded-lg bg-rose-50 dark:bg-rose-950/30 border border-rose-200 dark:border-rose-800 p-3">
                            <div className="flex items-start gap-2">
                                <XCircle size={14} className="text-rose-500 shrink-0 mt-0.5" />
                                <span className="text-xs font-medium text-rose-600 dark:text-rose-400">
                                    {formatWorkflowError(step.error)}
                                </span>
                            </div>
                        </div>
                    )}
                </div>
            )}
        </div>
    );
});

/* ──────────────────────────────────────────────────────────────────
 * WorkflowHeader - Compact workflow status card
 * ────────────────────────────────────────────────────────────────── */

const WorkflowHeader = React.memo(({ events, steps, isRunning, observation, workflow }) => {
    const { t } = useTranslation();
    const startEvent = events.find(e => e.type === 'start');
    const completeEvent = events.find(e => e.type === 'complete');
    const errorEvent = events.find(e => e.type === 'error' || e.type === 'dispatch_error');
    const wfName = observation ? workflow?.name : startEvent?.data?.workflow;
    const totalSteps = observation ? (workflow?.steps?.length ?? 0) : (startEvent?.data?.steps || 0);
    const completedSteps = steps.filter(s => s.status === 'completed').length;
    const failedSteps = steps.filter(s => s.status === 'failed').length;
    const startTime = observation ? Date.parse(observation.startedAt) / 1000 : startEvent?.timestamp;
    const endTime = observation ? Date.parse(observation.completedAt) / 1000 : (completeEvent?.timestamp || errorEvent?.timestamp);
    const duration = formatDuration(startTime, endTime);
    const overallStatus = observation ? observationOutcome(observation.status)
        : (errorEvent ? 'failed' : completeEvent ? 'completed' : isRunning ? 'running' : 'pending');
    const statusInfo = StepStatusMap[overallStatus] || StepStatusMap.pending;
    const StatusIcon = statusInfo.icon;
    const progress = totalSteps > 0 ? (completedSteps / totalSteps) * 100 : 0;

    return (
        <div className="rounded-xl border border-zinc-200 dark:border-zinc-700 bg-gradient-to-r from-zinc-50 to-white dark:from-zinc-800/50 dark:to-zinc-900/50 p-4">
            <div className="flex items-center gap-3 mb-3">
                <div className={`w-10 h-10 rounded-xl flex items-center justify-center ${
                    overallStatus === 'failed' ? 'bg-rose-100 dark:bg-rose-900/30' :
                    overallStatus === 'completed' ? 'bg-emerald-100 dark:bg-emerald-900/30' :
                    overallStatus === 'running' ? 'bg-blue-100 dark:bg-blue-900/30' :
                    'bg-zinc-100 dark:bg-zinc-800'
                }`}>
                    <StatusIcon size={20} className={statusInfo.color + (overallStatus === 'running' ? ' animate-spin' : '')} />
                </div>
                <div className="flex-1 min-w-0">
                    <div className="text-sm font-semibold text-zinc-900 dark:text-white truncate">{wfName || t('execution.sub_menu_execution')}</div>
                    <div className="flex items-center gap-2 mt-0.5">
                        <span className={`text-xs font-medium ${statusInfo.color}`}>
                            {t(statusInfo.label)}
                        </span>
                        {totalSteps > 0 && (
                            <span className="text-xs text-zinc-400">
                                · {t('execution.timeline.progress', { completed: completedSteps, total: totalSteps })}
                                {failedSteps > 0 && <span className="text-rose-500"> ({t('execution.timeline.failedSteps', { count: failedSteps })})</span>}
                            </span>
                        )}
                        {duration && <span className="text-xs text-zinc-400">· {duration}</span>}
                    </div>
                </div>
            </div>
            {totalSteps > 0 && (
                <div className="w-full h-1.5 rounded-full bg-zinc-200 dark:bg-zinc-700 overflow-hidden">
                    <div
                        className={`h-full rounded-full transition-all duration-500 ${
                            overallStatus === 'failed' ? 'bg-rose-500' : overallStatus === 'completed' ? 'bg-emerald-500' : 'bg-blue-500'
                        }`}
                        style={{ width: `${progress}%` }}
                    />
                </div>
            )}
        </div>
    );
});

/* ──────────────────────────────────────────────────────────────────
 * ExecutionTimeline - Main timeline container
 * ────────────────────────────────────────────────────────────────── */

const ExecutionTimeline = React.memo(({ events, isDark, isRunning, workflow, observation }) => {
    const { t } = useTranslation();
    const steps = useMemo(() => {
        const result = observation ? observedSteps(workflow, observation, events) : groupEventsByStep(events, workflow);
        if (result.length > 0) {
            console.log('[Timeline] steps:', result.map(s => ({ name: s.name, status: s.status, selfLoop: s.isSelfLoop, interactions: s.interactions.length })));
        }
        return result;
    }, [events, workflow, observation]);

    if (events.length === 0 && !observation) {
        return (
            <div className="h-full flex flex-col items-center justify-center text-zinc-400 dark:text-zinc-500 py-16">
                <div className="w-16 h-16 rounded-2xl bg-zinc-100 dark:bg-zinc-800 flex items-center justify-center mb-4">
                    <Clock size={28} strokeWidth={1.5} />
                </div>
                <p className="text-sm font-medium">{t('execution.waiting_execution')}</p>
                <p className="text-xs text-zinc-400 dark:text-zinc-500 mt-1">{t('execution.timeline.emptyHint')}</p>
            </div>
        );
    }

    return (
        <div className="space-y-3">
            <WorkflowHeader events={events} steps={steps} isRunning={isRunning} observation={observation} workflow={workflow} />
            {events.filter(event => ['resolution', 'error', 'dispatch_error'].includes(event.type)).map((event, index) => (
                <section key={index} role={event.type === 'resolution' ? 'status' : 'alert'}
                    className={`rounded-xl border p-4 ${event.type === 'resolution' ? 'border-blue-300 dark:border-blue-800' : 'border-rose-300 text-rose-600 dark:border-rose-800'}`}>
                    {event.type === 'resolution' && <h3 className="font-semibold mb-2">{t('execution.roleResolution')}</h3>}
                    <p className="text-xs whitespace-pre-wrap break-words">{event.type === 'resolution'
                        ? formatRoleResolution(event.data) : formatWorkflowError(event.data)}</p>
                </section>
            ))}
            <div className="space-y-3">
                {steps.map((step, idx) => (
                    <StepPhase key={step.ref ?? idx} step={step} isDark={isDark} />
                ))}
            </div>

        </div>
    );
});

export default ExecutionTimeline;
