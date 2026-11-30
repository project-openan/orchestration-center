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
import React, { useCallback, useEffect, useMemo, useState, useRef } from 'react';
import {
    ReactFlow,
    ReactFlowProvider,
    Controls,
    Background,
    MarkerType,
    useReactFlow,
    useNodesState,
    useEdgesState,
    addEdge,
    reconnectEdge
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import CustomEdge from './CustomEdge';
import { Bot, ChevronDown, ChevronRight, Layers, TriangleAlert, X } from 'lucide-react';
import { useTranslation } from "react-i18next";

import AgentNode from './CustomNodes/AgentNode/index.jsx';
import { EndNode, StartNode } from "./CustomNodes/CircleNode/index.jsx";
import { SmartStepEdge } from '@tisoap/react-flow-smart-edge';
import FloatingEdge from "./CustomEdges/FloatingEdge/index.jsx";
import Toolbar from "./toolbar/index.jsx";
import ToolbarLite from "./toolbar_lite/index.jsx";
import WorkflowLoader from "./loading/index.jsx";
import PropertyPanel from "./property_panel/index.jsx";
import Sidebar from "./sidebar/index.jsx";
import RoleSidebar from './sidebar/RoleSidebar.jsx';
import { normalizeStatus, BACKEND_STATUS, transformWorkflowToReactFlow } from './utils/index.jsx';
import { AgentRegistryBadges, matchAgentInfo, useAgentRegistryStatus } from './agent_registry.jsx';
import { hasRoleTasks, workflowBinding, approvedRoleSkills, createRoleTask, filterNodeChanges, filterEdgeChanges } from './rolePolicy.js';
import { useRoleCatalog, decorateRoleNodes } from './roleCatalog.js';


const nodeTypes = {
    agentNode: AgentNode,
    startNode: StartNode,
    endNode: EndNode,
};

const edgeTypes = {
    smart: SmartStepEdge,
    floating: FloatingEdge,
    custom: CustomEdge,
};

const STATUS_CHIP = {
    success: { dot: 'bg-emerald-500', chip: 'border-emerald-500/40 bg-emerald-500/10 text-emerald-500' },
    running: { dot: 'bg-blue-500 animate-pulse', chip: 'border-blue-500/40 bg-blue-500/10 text-blue-500' },
    failed: { dot: 'bg-rose-500', chip: 'border-rose-500/40 bg-rose-500/10 text-rose-500' },
    pending: { dot: 'bg-zinc-400 dark:bg-zinc-500', chip: 'border-zinc-400/40 bg-zinc-500/10 text-zinc-500 dark:border-zinc-600 dark:text-zinc-400' },
};

const normalizeStatusKey = (status) => {
    const s = String(status || '').toLowerCase().trim();
    if (['running', 'current', 'executing', 'active'].includes(s)) return 'running';
    if (['success', 'completed', 'executed', 'finished'].includes(s)) return 'success';
    if (['failed', 'error', 'stopped'].includes(s)) return 'failed';
    return 'pending';
};

const AGENT_CHIP_COLORS = ['bg-blue-500', 'bg-purple-500', 'bg-teal-500', 'bg-orange-500', 'bg-pink-500', 'bg-emerald-500', 'bg-indigo-500', 'bg-cyan-500'];

const agentAvatarClass = (agentName) => {
    if (!agentName) return 'bg-slate-400';
    let hash = 0;
    for (let i = 0; i < agentName.length; i++) {
        hash = agentName.charCodeAt(i) + ((hash << 5) - hash);
    }
    return AGENT_CHIP_COLORS[Math.abs(hash) % AGENT_CHIP_COLORS.length];
};

const StatusPill = ({ status, isDark, t }) => {
    const key = normalizeStatusKey(status);
    const meta = STATUS_CHIP[key];
    return (
        <span className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full border text-[10px] font-bold ${meta.chip}`}>
            <span className={`w-1.5 h-1.5 rounded-full ${meta.dot}`} />
            {t(`workflow.panel.status_${key}`)}
            {status && !['running', 'success', 'failed', 'pending'].includes(String(status).toLowerCase()) && (
                <span className="opacity-60 font-medium">{String(status).toLowerCase()}</span>
            )}
        </span>
    );
};

const DetailSectionTitle = ({ children, isDark, trailing }) => (
    <div className="flex items-center gap-2">
        <span className={`text-[10px] font-bold uppercase tracking-[0.14em] ${isDark ? 'text-zinc-500' : 'text-slate-400'}`}>
            {children}
        </span>
        <span className={`h-px flex-1 ${isDark ? 'bg-zinc-800/80' : 'bg-slate-200/70'}`} />
        {trailing}
    </div>
);

const DetailRow = ({ label, children, isDark }) => (
    <div className="grid grid-cols-[88px_1fr] items-start gap-3 py-1.5">
        <span className={`text-[11px] leading-5 font-medium ${isDark ? 'text-zinc-500' : 'text-slate-400'}`}>{label}</span>
        <span className={`text-[13px] leading-5 font-medium break-words ${isDark ? 'text-zinc-200' : 'text-slate-800'}`}>
            {children || '-'}
        </span>
    </div>
);

const DetailIOBlock = ({ title, value, emptyText, isDark }) => {
    const [open, setOpen] = useState(false);
    if (!value) return null;
    return (
        <div className={`rounded-xl border overflow-hidden ${isDark ? 'border-zinc-800 bg-zinc-900/70' : 'border-slate-200 bg-white'}`}>
            <button
                type="button"
                onClick={() => setOpen(!open)}
                className={`w-full flex items-center gap-2 px-3 py-2 text-left transition-colors ${isDark ? 'hover:bg-zinc-800/60' : 'hover:bg-slate-100/80'}`}
            >
                <span className={`text-[11px] font-bold uppercase tracking-wide ${isDark ? 'text-zinc-400' : 'text-slate-500'}`}>{title}</span>
                <span className={`ml-auto ${isDark ? 'text-zinc-500' : 'text-slate-400'}`}>
                    {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                </span>
            </button>
            {open && (
                <pre className={`mx-2 mb-2 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-lg p-3 text-[11px] leading-relaxed border ${isDark ? 'bg-zinc-950/70 text-zinc-300 border-zinc-800' : 'bg-slate-50 text-slate-700 border-slate-200'}`}>
                    {typeof value === 'object' ? JSON.stringify(value, null, 2) : (value || emptyText)}
                </pre>
            )}
        </div>
    );
};

const DetailCallout = ({ label, children, isDark }) => (
    <div className={`relative rounded-xl border p-3 pl-4 overflow-hidden ${isDark ? 'bg-blue-500/[0.08] border-blue-500/30' : 'bg-blue-50/80 border-blue-200'}`}>
        <span className={`absolute left-0 top-0 bottom-0 w-1 ${isDark ? 'bg-blue-500/80' : 'bg-blue-500'}`} />
        {label && (
            <div className={`text-[10px] font-bold uppercase tracking-wide mb-1 ${isDark ? 'text-blue-400' : 'text-blue-600'}`}>
                {label}
            </div>
        )}
        <div className={`text-[13px] leading-relaxed font-medium break-words whitespace-pre-wrap ${isDark ? 'text-zinc-100' : 'text-slate-800'}`}>
            {children}
        </div>
    </div>
);

const WorkflowViewDetails = ({ selected, isDark, onClose }) => {
    const { t } = useTranslation();
    const registry = useAgentRegistryStatus();
    const node = selected?.node;
    if (!node) return null;

    const data = node.data || {};
    const subtasks = data.subtasks || [];
    const selectedIndex = selected.subtaskIndex;
    const selectedTask = Number.isInteger(selectedIndex) ? subtasks[selectedIndex] : null;
    const title = data.label || data.name || node.id;
    const panelTitle = t('workflow.panel.nodeConfig');
    const selectedSkillMeta = selectedTask?.skillsList?.find(s => s.name === selectedTask.skill)
        || data.skillsList?.find(s => s.name === selectedTask?.skill);

    return (
        <div className={`flex flex-col h-full w-full ${isDark
            ? 'bg-gradient-to-b from-zinc-900 via-zinc-900 to-zinc-900/90 text-zinc-200'
            : 'bg-gradient-to-b from-white to-slate-50/70 text-slate-800'}`}>
            <div className={`shrink-0 px-4 pt-4 pb-3 border-b ${isDark ? 'border-zinc-800/80 bg-zinc-900/40' : 'border-slate-200/70 bg-white/70'}`}>
                <div className="flex items-start justify-between gap-2">
                    <div className="flex items-center gap-2.5 min-w-0">
                        <div className="w-9 h-9 rounded-xl bg-gradient-to-br from-blue-500 to-indigo-600 flex items-center justify-center shrink-0 shadow-md shadow-blue-500/25">
                            <Bot size={16} className="text-white" />
                        </div>
                        <div className="min-w-0">
                            <div className={`text-[10px] font-bold uppercase tracking-[0.14em] ${isDark ? 'text-zinc-500' : 'text-slate-400'}`}>
                                {panelTitle}
                            </div>
                            <h3 className="text-sm font-bold truncate leading-tight mt-0.5">{title}</h3>
                        </div>
                    </div>
                    <button
                        type="button"
                        onClick={onClose}
                        className={`shrink-0 p-1.5 rounded-lg transition-colors ${isDark ? 'hover:bg-zinc-800 text-zinc-500 hover:text-zinc-300' : 'hover:bg-slate-100 text-slate-400 hover:text-slate-600'}`}
                        title={t('common.close')}
                    >
                        <X size={15} />
                    </button>
                </div>
            </div>

            <div className="p-4 space-y-4 flex-1 overflow-y-auto custom-scrollbar">
                {/* Agent first — registry-linked publish/health status */}
                {selectedTask && (
                    <section className="space-y-2">
                        <DetailSectionTitle isDark={isDark}>{t('workflow.panel.agentSection')}</DetailSectionTitle>
                        <div className={`rounded-xl border p-3 ${isDark ? 'border-zinc-800/80 bg-zinc-900/50' : 'border-slate-200/80 bg-white'}`}>
                            <div className="flex items-center gap-3">
                                <div className={`w-9 h-9 rounded-xl flex items-center justify-center shrink-0 ${agentAvatarClass(selectedTask.agent)}`}>
                                    <Bot size={16} className="text-white" />
                                </div>
                                <div className="min-w-0">
                                    <div className={`text-[10px] font-bold uppercase tracking-wide ${isDark ? 'text-zinc-500' : 'text-slate-400'}`}>
                                        {t('workflow.panel.agentName')}
                                    </div>
                                    <div className="flex items-center gap-2 flex-wrap">
                                        <span className="text-[13px] font-bold truncate" title={selectedTask.agent}>
                                            {selectedTask.roleName || selectedTask.agent || '-'}
                                        </span>
                                        <AgentRegistryBadges info={matchAgentInfo(registry, selectedTask.agent)} isDark={isDark} t={t} />
                                    </div>
                                </div>
                            </div>
                            {(() => {
                                const info = matchAgentInfo(registry, selectedTask.agent);
                                return info && info.publishStatus && info.publishStatus !== 'published' ? (
                                    <div className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-3 flex items-start gap-2.5">
                                        <TriangleAlert size={15} className="text-amber-500 shrink-0 mt-0.5" />
                                        <div className="min-w-0">
                                            <div className="text-[11px] font-black uppercase tracking-wide text-amber-600 dark:text-amber-400">{t('workflow.panel.unpublished_title')}</div>
                                            <div className="text-xs text-zinc-600 dark:text-zinc-300 mt-0.5">{t('workflow.panel.unpublished_hint', { agent: selectedTask.agent || '-', status: t('workflow.panel.pub_' + info.publishStatus) })}</div>
                                        </div>
                                    </div>
                                ) : null;
                            })()}
                        </div>
                    </section>
                )}
                <section className="space-y-1.5">
                    <DetailSectionTitle isDark={isDark}>{t('workflow.panel.basicInfo')}</DetailSectionTitle>
                    <div className={`rounded-xl border px-3 py-1.5 ${isDark ? 'border-zinc-800/80 bg-zinc-900/50' : 'border-slate-200/80 bg-white'}`}>
                        <DetailRow label={t('workflow.panel.stepName')} isDark={isDark}>{data.label || data.name || node.id}</DetailRow>
                        <div className="grid grid-cols-[88px_1fr] items-center gap-3 py-1.5">
                            <span className={`text-[11px] leading-5 font-medium ${isDark ? 'text-zinc-500' : 'text-slate-400'}`}>{t('workflow.panel.status')}</span>
                            <span><StatusPill status={data.status} isDark={isDark} t={t} /></span>
                        </div>
                        {!selectedTask && data.description && (
                            <div className="pt-1.5">
                                <DetailCallout label={t('workflow.panel.taskDesc')} isDark={isDark}>{data.description}</DetailCallout>
                            </div>
                        )}
                    </div>
                </section>

                {selectedTask ? (
                    <section className="space-y-2">
                        <DetailSectionTitle isDark={isDark}>{t('workflow.panel.taskSection')}</DetailSectionTitle>
                        {(selectedTask.description || selectedSkillMeta?.description) && (
                            <DetailCallout label={t('workflow.panel.taskDesc')} isDark={isDark}>
                                {selectedTask.description || selectedSkillMeta?.description}
                            </DetailCallout>
                        )}
<div className={`rounded-xl border px-3 py-1.5 ${isDark ? 'border-zinc-800/80 bg-zinc-900/50' : 'border-slate-200/80 bg-white'}`}>
                                    <div className="grid grid-cols-[88px_1fr] items-center gap-3 py-1">
                                        <span className={`text-[11px] leading-5 font-medium ${isDark ? 'text-zinc-500' : 'text-slate-400'}`}>{t('workflow.panel.status')}</span>
                                        <span><StatusPill status={selectedTask.status || data.status} isDark={isDark} t={t} /></span>
                                    </div>
                                </div>
                        <div className={`rounded-xl border px-3 py-1.5 ${isDark ? 'border-zinc-800/80 bg-zinc-900/50' : 'border-slate-200/80 bg-white'}`}>
                            <DetailRow label={t('workflow.panel.executeSkill')} isDark={isDark}>{selectedTask.skill}</DetailRow>
                        </div>
                        <DetailIOBlock title={t('workflow.panel.inputDefine')} value={selectedTask.inputs || selectedSkillMeta?.inputs} emptyText={t('workflow.panel.noInput')} isDark={isDark} />
                        <DetailIOBlock title={t('workflow.panel.outputDefine')} value={selectedTask.outputs || selectedSkillMeta?.outputs} emptyText={t('workflow.panel.noOutput')} isDark={isDark} />
                    </section>
                ) : (
                    <section className="space-y-2">
                        <DetailSectionTitle isDark={isDark} trailing={
                            <span className={`text-[10px] font-bold px-1.5 py-0.5 rounded-full ${isDark ? 'bg-zinc-800 text-zinc-400' : 'bg-slate-100 text-slate-500'}`}>
                                {subtasks.length}
                            </span>
                        }>
                            {t('workflow.panel.subtasks')}
                        </DetailSectionTitle>
                        <div className="flex flex-col gap-2">
                            {subtasks.map((task, idx) => {
                                const statusKey = normalizeStatusKey(task.status || data.status);
                                const chip = STATUS_CHIP[statusKey];
                                return (
                                    <button
                                        key={`${task.skill || 'skill'}-${idx}`}
                                        type="button"
                                        onClick={() => selected.onSelectSubtask?.(idx)}
                                        className={`text-left rounded-xl border p-3 transition-all group ${isDark
                                            ? 'bg-zinc-900/60 border-zinc-800 hover:bg-zinc-800/80 hover:border-zinc-700'
                                            : 'bg-white border-slate-200 hover:bg-slate-50 hover:border-slate-300'}`}
                                    >
                                        <div className="flex items-center justify-between gap-2">
                                            <span className={`inline-flex items-center gap-1.5 text-[10px] font-bold uppercase tracking-wide text-white px-2 py-0.5 rounded-md ${agentAvatarClass(task.agent)}`} title={task.agent}>
                                                {task.roleName || task.agent || '-'}
                                            </span>
                                            <span className={`inline-flex items-center gap-1 text-[10px] font-semibold ${chip.chip.split(' ').slice(2).join(' ')}`}>
                                                <span className={`w-1.5 h-1.5 rounded-full ${chip.dot}`} />
                                                {t(`workflow.panel.status_${statusKey}`)}
                                            </span>
                                        </div>
                                        <div className="mt-1"><AgentRegistryBadges info={matchAgentInfo(registry, task.agent)} isDark={isDark} t={t} /></div>
                                        {task.description && (
                                            <p className={`mt-1 text-[11px] leading-relaxed line-clamp-3 font-medium ${isDark ? 'text-zinc-300' : 'text-slate-600'}`}>
                                                {task.description}
                                            </p>
                                        )}
                                        <div className={`mt-1.5 text-[13px] font-semibold break-words ${isDark ? 'text-zinc-200' : 'text-slate-800'}`}>
                                            {task.skill || t('node_label.no_skill')}
                                        </div>
                                    </button>
                                );
                            })}
                            {subtasks.length === 0 && (
                                <div className={`rounded-xl border border-dashed p-4 text-center text-xs ${isDark ? 'border-zinc-800 text-zinc-500' : 'border-slate-200 text-slate-400'}`}>
                                    {t('node_label.no_subtasks')}
                                </div>
                            )}
                        </div>
                    </section>
                )}
            </div>
        </div>
    );
};

const initialEditNodes = [
    {
        id: 'startNode',
        type: 'startNode',
        position: { x: 50, y: 300 },
        deletable: false,
        data: { description: 'this is the start node', name: 'start_node', status: 'start-event' }
    },
    {
        id: 'endNode',
        type: 'endNode',
        position: { x: 1000, y: 300 },
        deletable: false,
        data: { description: 'this is a end node.', status: 'end_node', type: 'end-event' }
    }
];

const isBoundaryNode = (node) => node?.type === 'startNode' || node?.type === 'endNode';

const FlowInner = ({
    mode,
    isDark,
    // View Mode Props
    viewNodes = [],
    viewEdges = [],
    onSelectChange,
    // Edit Mode Props
    importedNodes,
    importedEdges,
    workflowId,
    workflowName,
    workflowDescription,
    workflowMetadata,
    displayCatalog,
    catalogUnavailable,
    catalogLoading,
    roleMode,
    onCancel,
    onSaveSuccess,
    onDirtyChange
}) => {
    const { t } = useTranslation();
    const registryMap = useAgentRegistryStatus();
    const { screenToFlowPosition, fitView, setCenter, getNode } = useReactFlow();
    const [rfInstance, setRfInstance] = useState(null);

    const themeClasses = useMemo(() => ({
        container: isDark ? 'bg-[#0f172a] text-slate-200' : 'bg-[#f8fafc] text-slate-900',
        gridColor: isDark ? '#334155' : '#cbd5e1',
        activeEdgeColor: '#3b82f6',
        activeStrokeWidth: 2,
        inactiveEdgeColor: isDark ? '#475569' : '#94a3b8',
        inactiveStrokeWidth: 1,
        panel: isDark ? 'bg-zinc-900/80 border-zinc-700 shadow-[0_0_20px_rgba(0,0,0,0.4)]' : 'bg-white/80 border-white/20 shadow-2xl',
    }), [isDark]);

    const [viewSelectedNodeId, setViewSelectedNodeId] = useState(null);
    const [viewSelectedElement, setViewSelectedElement] = useState(null);

    // Adjustable width for the view-mode step-details panel (drag the left
    // edge; double-click the handle to reset). Persisted per browser.
    const containerRef = useRef(null);
    const panelResizeRef = useRef(null);
    const DEFAULT_VIEW_PANEL_WIDTH = 320;
    const VIEW_PANEL_MIN_WIDTH = 280;
    const [viewPanelWidth, setViewPanelWidth] = useState(() => {
        try {
            const saved = Number(localStorage.getItem('workflow-view-panel-width'));
            return saved >= VIEW_PANEL_MIN_WIDTH ? saved : DEFAULT_VIEW_PANEL_WIDTH;
        } catch {
            return DEFAULT_VIEW_PANEL_WIDTH;
        }
    });
    const [panelResizing, setPanelResizing] = useState(false);

    useEffect(() => {
        try { localStorage.setItem('workflow-view-panel-width', String(viewPanelWidth)); } catch { /* ignore */ }
    }, [viewPanelWidth]);

    const handlePanelPointerDown = useCallback((e) => {
        e.preventDefault();
        e.stopPropagation();
        panelResizeRef.current = e.pointerId;
        try { e.currentTarget.setPointerCapture(e.pointerId); } catch { /* ignore */ }
        setPanelResizing(true);
    }, []);

    const handlePanelPointerMove = useCallback((e) => {
        if (panelResizeRef.current === null) return;
        const rect = containerRef.current?.getBoundingClientRect();
        if (!rect) return;
        const raw = Math.round(rect.right - e.clientX - 16);
        const max = Math.max(VIEW_PANEL_MIN_WIDTH, Math.floor(rect.width * 0.75));
        setViewPanelWidth(Math.min(Math.max(raw, VIEW_PANEL_MIN_WIDTH), max));
    }, []);

    const handlePanelPointerUp = useCallback((e) => {
        if (panelResizeRef.current === null) return;
        panelResizeRef.current = null;
        setPanelResizing(false);
        try { e.currentTarget.releasePointerCapture(e.pointerId); } catch { /* ignore */ }
    }, []);

    const [viewPositionNodes, setViewPositionNodes, onViewNodesChange] = useNodesState([]);
    const [viewPositionEdges, setViewPositionEdges, onViewEdgesChange] = useEdgesState([]);

    const selectViewNode = useCallback((node, subtaskIndex = null) => {
        setViewSelectedNodeId(node.id);
        setViewSelectedElement({ node, subtaskIndex });
        if (onSelectChange) onSelectChange(node);
    }, [onSelectChange]);

    const processedNodes = useMemo(() => {
        if (mode !== 'view') return [];
        return viewNodes.map(node => {
            const agents = (node.data?.subtasks?.length
                ? node.data.subtasks.map(s => s.agent).filter(Boolean)
                : [node.data?.agent].filter(Boolean));
            const agentUnpublished = agents.some(a => {
                const info = matchAgentInfo(registryMap, a);
                return info && info.publishStatus && info.publishStatus !== 'published';
            });
            return {
            ...node,
            data: {
                ...node.data,
                isDark,
                agentUnpublished,
                selectedSubtaskIndex: node.id === viewSelectedElement?.node?.id ? viewSelectedElement.subtaskIndex : null,
                onSubtaskClick: (subtaskIndex) => selectViewNode(node, subtaskIndex),
            },
            selected: node.id === viewSelectedNodeId,
            zIndex: 100,
        };
        });
    }, [viewNodes, viewSelectedNodeId, viewSelectedElement, selectViewNode, isDark, mode, registryMap]);

    const processedEdges = useMemo(() => {
        if (mode !== 'view') return [];

        const nodeMap = new Map();
        viewNodes.forEach(n => {
            nodeMap.set(n.id, {
                status: n.data?.status || 'not_executed',
                type: n.type
            });
        });

        const sourceOutgoingStats = new Map();
        viewEdges.forEach(edge => {
            const targetNode = nodeMap.get(edge.target);
            if (!targetNode) return;
            if (!sourceOutgoingStats.has(edge.source)) {
                sourceOutgoingStats.set(edge.source, { hasExecutedChild: false });
            }
            const stats = sourceOutgoingStats.get(edge.source);
            if (['executed', 'success'].includes(targetNode.status) && targetNode.type !== 'endNode') {
                stats.hasExecutedChild = true;
            }
        });

        return viewEdges.map(edge => {
            const sourceNode = nodeMap.get(edge.source);
            const targetNode = nodeMap.get(edge.target);
            const sourceStats = sourceOutgoingStats.get(edge.source);

            if (!sourceNode || !targetNode) {
                if (edge.target === 'END_OF_WORKFLOW' && sourceNode && ['executed', 'success'].includes(sourceNode.status)) {
                    return {
                        ...edge,
                        type: 'custom',
                        animated: true,
                        style: { ...edge.style, stroke: themeClasses.activeEdgeColor, strokeWidth: 3, opacity: 1 },
                        markerEnd: { type: MarkerType.ArrowClosed, color: themeClasses.activeEdgeColor },
                        zIndex: 10,
                    };
                }
                return {
                ...edge,
                type: 'custom',
                style: { ...edge.style, stroke: themeClasses.inactiveEdgeColor, strokeWidth: 2, opacity: 0.5 },
                markerEnd: { type: MarkerType.ArrowClosed, color: themeClasses.inactiveEdgeColor }
                };
            }

            const isSourcePassed = ['executed', 'current', 'success', 'running'].includes(sourceNode.status) || sourceNode.type === 'startNode' || sourceNode.id === 'START_NODE';
            const isTargetActive = ['executed', 'current', 'success', 'running', 'failed'].includes(targetNode.status);
            let isActive = isSourcePassed && isTargetActive;

            if (isActive && (targetNode.type === 'endNode' || targetNode.id === 'END_OF_WORKFLOW' || ['current', 'running'].includes(targetNode.status))) {
                if (sourceStats && sourceStats.hasExecutedChild) isActive = false;
            }

            if (!isActive && edge.target === 'END_OF_WORKFLOW' && ['executed', 'success'].includes(sourceNode.status)) {
                isActive = true;
            }

            return {
                ...edge,
                type: 'custom',
                label: edge.label || null,
                data: { ...edge.data, condition: edge.data?.condition || edge.label || '' },
                animated: true,
                style: {
                    ...edge.style,
                    stroke: isActive ? themeClasses.activeEdgeColor : themeClasses.inactiveEdgeColor,
                    strokeWidth: isActive ? 3 : 2,
                    opacity: isActive ? 1 : 0.6,
                },
                markerEnd: {
                    type: MarkerType.ArrowClosed,
                    color: isActive ? themeClasses.activeEdgeColor : themeClasses.inactiveEdgeColor,
                },
                zIndex: isActive ? 10 : 0,
            };
        });
    }, [viewEdges, viewNodes, themeClasses, mode]);

    useEffect(() => {
        if (mode === 'view' && processedNodes.length > 0) {
            setViewPositionNodes(prev => {
                if (prev.length === 0) return processedNodes;
                const prevPositions = new Map(prev.map(n => [n.id, n.position]));
                return processedNodes.map(node => ({
                    ...node,
                    position: prevPositions.get(node.id) || node.position,
                }));
            });
        }
    }, [processedNodes, mode]);

    useEffect(() => {
        if (mode === 'view') {
            setViewPositionEdges(processedEdges);
        }
    }, [processedEdges, mode]);

    const lastCenteredNodeId = useRef(null);

    useEffect(() => {
        if (mode === 'view' && viewNodes.length > 0) {
            // Priority 1: Specifically marked 'running' or 'current' nodes
            let activeNode = viewNodes.find(n => {
                const s = String(n.data?.status || '').toLowerCase().trim();
                if (n.type === 'startNode' || n.type === 'endNode') return false;
                return (s === 'running' || s === 'executing' || s === 'current' || s === 'active' || s === 'processing');
            });

            // Priority 2: Nodes that are NOT pending or success (like failed)
            if (!activeNode) {
                activeNode = viewNodes.find(n => {
                    const normalizedStatus = normalizeStatus(n.data?.status);
                    if (n.type !== 'agentNode') return false;
                    return normalizedStatus !== BACKEND_STATUS.PENDING && normalizedStatus !== BACKEND_STATUS.SUCCESS;
                });
            }

            // Priority 3: The last 'success' node (if no focus otherwise)
            if (!activeNode) {
                const successNodes = viewNodes.filter(n => normalizeStatus(n.data?.status) === BACKEND_STATUS.SUCCESS && n.type === 'agentNode');
                if (successNodes.length > 0) {
                    activeNode = successNodes[successNodes.length - 1];
                }
            }

            if (activeNode) {
                if (activeNode.id !== lastCenteredNodeId.current) {
                    lastCenteredNodeId.current = activeNode.id;

                    // Auto-select to visually emphasize the node
                    setViewSelectedNodeId(activeNode.id);

                    const timer = setTimeout(() => {
                        const internalNode = getNode(activeNode.id);
                        const width = internalNode?.measured?.width || activeNode.width || 260;
                        const height = internalNode?.measured?.height || activeNode.height || 110;

                        const centerX = activeNode.position.x + width / 2;
                        const centerY = activeNode.position.y + height / 2;

                        setCenter(centerX, centerY, { zoom: 1.25, duration: 1200 });
                    }, 100);
                    return () => clearTimeout(timer);
                }
            } else if (!lastCenteredNodeId.current) {
                const timer = setTimeout(() => {
                    fitView({ padding: 0.2, duration: 1000 });
                }, 200);
                return () => clearTimeout(timer);
            }
        } else if (mode === 'view' && viewNodes.length === 0) {
            lastCenteredNodeId.current = null;
            setViewSelectedElement(null);
        }
    }, [viewNodes, setCenter, getNode, fitView, mode]);

    useEffect(() => {
        if (mode !== 'view' || !viewSelectedElement) return;
        const latestNode = viewNodes.find(node => node.id === viewSelectedElement.node.id);
        if (!latestNode) {
            setViewSelectedElement(null);
            setViewSelectedNodeId(null);
            return;
        }
        if (latestNode !== viewSelectedElement.node) {
            setViewSelectedElement({ ...viewSelectedElement, node: latestNode });
        }
    }, [mode, viewNodes, viewSelectedElement]);



    const [editNodes, setEditNodes, onNodesChange] = useNodesState(initialEditNodes);
    const [editEdges, setEditEdges, onEdgesChange] = useEdgesState([]);
    const sourceBinding = workflowBinding(importedNodes, workflowBinding(workflowMetadata));
    const canvasBinding = workflowBinding(editNodes, roleMode ? 'role' : 'instance');
    const mixedWorkflow = workflowBinding(workflowMetadata) === 'mixed' || sourceBinding === 'mixed' || canvasBinding === 'mixed'
        || (hasRoleTasks(workflowMetadata) && sourceBinding === 'instance' && importedNodes?.some(node => node.type === 'agentNode'));
    const catalogEmpty = roleMode && displayCatalog && approvedRoleSkills(displayCatalog).size === 0;
    const protectedWorkflow = mixedWorkflow || (roleMode && (!displayCatalog || catalogEmpty));
    const [canvasError, setCanvasError] = useState('');
    const [selectedElement, setSelectedElement] = useState(null);
    const [isDirty, setIsDirty] = useState(false);
    const [showExitConfirm, setShowExitConfirm] = useState(false);
    const [phenomenon, setPhenomenon] = useState('');
    // Mutable copy of workflowMetadata.steps: the saved design snapshot for
    // protected canvases. transformReactFlowToPSOP serializes this detached
    // snapshot (never the canvas), so role task content edits must land here.
    const [prevMetadata, setPrevMetadata] = useState(workflowMetadata);
    const [designSteps, setDesignSteps] = useState(() => JSON.parse(JSON.stringify(workflowMetadata?.steps || [])));
    if (prevMetadata !== workflowMetadata) {
        setPrevMetadata(workflowMetadata);
        setDesignSteps(JSON.parse(JSON.stringify(workflowMetadata?.steps || [])));
    }

    useEffect(() => {
        if (mode === 'edit') {
            setEditNodes((importedNodes?.length ? importedNodes : initialEditNodes).map(node => ({
                ...node,
                zIndex: 100,
            })));
            setIsDirty(false);
            setSelectedElement(null);
        }
    }, [importedNodes, setEditNodes, mode]);

    useEffect(() => {
        if (mode === 'edit') {
            setEditNodes(nds => nds.map(node => ({
                ...node,
                deletable: !protectedWorkflow && !isBoundaryNode(node),
                data: { ...node.data, isDark, editable: !protectedWorkflow }
            })));
        }
    }, [isDark, mode, setEditNodes, protectedWorkflow, importedNodes]);

    useEffect(() => {
        if (mode === 'edit') {
            setEditEdges((importedEdges || []).map(edge => ({
                ...edge,
                type: 'custom',
                data: { ...edge.data, condition: edge.data?.condition || edge.label || '' },
                zIndex: 0,
                animated: true,
                style: { strokeWidth: 3 },
            })));
            setIsDirty(false);
        }
    }, [importedEdges, setEditEdges, mode]);

    useEffect(() => {
        if (mode === 'edit') {
            setEditEdges(eds => eds.map(edge => ({
                ...edge,
                deletable: !protectedWorkflow,
                style: { ...edge.style, stroke: isDark ? '#3b82f6' : '#2563eb' },
            })));
        }
    }, [isDark, mode, setEditEdges, protectedWorkflow, importedEdges]);

    // Track changes for isDirty
    const onNodesChangeWithDirty = useCallback((changes) => {
        // Defence in depth: never let a keyboard shortcut, controls action, or
        // downstream change stream remove the system-managed START/END markers.
        const safeChanges = filterNodeChanges(changes, editNodes, protectedWorkflow);
        onNodesChange(safeChanges);
        const hasChange = safeChanges.some(c => c.type === 'position' || c.type === 'remove' || c.type === 'add' || c.type === 'reset');
        if (hasChange) setIsDirty(true);
    }, [onNodesChange, editNodes, protectedWorkflow]);

    const onBeforeDelete = useCallback(async ({ nodes: nodesToDelete = [], edges: edgesToDelete = [] }) => ({
        nodes: protectedWorkflow ? [] : nodesToDelete.filter(node => !isBoundaryNode(node)),
        edges: protectedWorkflow ? [] : edgesToDelete,
    }), [protectedWorkflow]);

    const onEdgesChangeWithDirty = useCallback((changes) => {
        const safeChanges = filterEdgeChanges(changes, protectedWorkflow);
        onEdgesChange(safeChanges);
        const hasChange = safeChanges.some(c => c.type === 'remove' || c.type === 'add' || c.type === 'reset');
        if (hasChange) setIsDirty(true);
    }, [onEdgesChange, protectedWorkflow]);

    useEffect(() => {
        const handleBeforeUnload = (e) => {
            if (isDirty && mode === 'edit') {
                e.preventDefault();
                e.returnValue = '';
            }
        };
        window.addEventListener('beforeunload', handleBeforeUnload);
        return () => window.removeEventListener('beforeunload', handleBeforeUnload);
    }, [isDirty, mode]);

    const handleCancel = useCallback(() => {
        if (isDirty) {
            setShowExitConfirm(true);
        } else {
            onCancel();
        }
    }, [isDirty, onCancel]);

    // Lift the dirty flag so outer navigation (e.g. the global header back
    // button) can guard against losing unsaved edits
    useEffect(() => {
        if (onDirtyChange) onDirtyChange(isDirty);
    }, [isDirty, onDirtyChange]);

    const handleSaveSuccess = useCallback((savedId, savedDesign) => {
        setIsDirty(false);
        if (!onSaveSuccess) return;
        if (!savedDesign) { onSaveSuccess(savedId); return; }
        // Refresh the parent's view as well as its metadata: returning to the
        // detail view must not reopen the pre-edit topology on the next edit.
        const graph = transformWorkflowToReactFlow(savedDesign);
        graph.nodes = graph.nodes.map(node => {
            const current = editNodes.find(item => node.type === 'agentNode'
                ? item.type === 'agentNode' && (item.data?.label?.trim() || item.id) === node.id
                : item.type === node.type);
            return current ? { ...node, position: current.position } : node;
        });
        onSaveSuccess(savedId, savedDesign, graph);
    }, [onSaveSuccess, editNodes]);

    // Content edits update the canvas and the compatibility snapshot. Mixed
    // designs keep their existing content-only correction path.
    const handleRoleTaskContentChange = useCallback((nodeId, taskIndex, patch) => {
        if (!displayCatalog || approvedRoleSkills(displayCatalog).size === 0) return;
        const task = editNodes.find(node => node.id === nodeId)?.data?.subtasks?.[taskIndex];
        if (task?.binding !== 'role') return;
        const taskId = task.task_id || null;
        const safePatch = Object.fromEntries(['description', 'agent', 'role_version', 'skill']
            .filter(key => Object.hasOwn(patch, key)).map(key => [key, patch[key]]));
        patch = safePatch;
        setEditNodes(nds => nds.map(node => {
            if (node.id !== nodeId) return node;
            const subtasks = (node.data.subtasks || []).map((task, i) => (
                i === taskIndex ? { ...task, ...patch } : task
            ));
            return { ...node, data: { ...node.data, subtasks } };
        }));
        setDesignSteps(steps => steps.map(step => {
            if (step.name !== nodeId) return step;
            const subtasks = (step.subtasks || []).map((task, i) => (
                (taskId ? task.task_id === taskId : i === taskIndex) ? { ...task, ...patch } : task
            ));
            return { ...step, subtasks };
        }));
        setIsDirty(true);
    }, [displayCatalog, setEditNodes, editNodes, setDesignSteps]);

    const onDeleteSelected = useCallback(() => {
        if (!selectedElement || protectedWorkflow) return;
        // Guard by type so both id schemes ('startNode'/'endNode' on a blank
        // canvas and 'START_NODE'/'END_OF_WORKFLOW' on imported workflows) are covered
        const selNode = editNodes.find(n => n.id === selectedElement.id);
        if (selNode && (selNode.type === 'startNode' || selNode.type === 'endNode')) return;

        if (editNodes.some(n => n.id === selectedElement.id)) {
            setEditNodes((nds) => nds.filter((node) => node.id !== selectedElement.id));
            setEditEdges((eds) => eds.filter((edge) => edge.source !== selectedElement.id && edge.target !== selectedElement.id));
        } else {
            setEditEdges((eds) => eds.filter((edge) => edge.id !== selectedElement.id));
        }
        setSelectedElement(null);
        setIsDirty(true);
    }, [selectedElement, editNodes, setEditNodes, setEditEdges, protectedWorkflow]);

    // React Flow v12 re-invokes onSelectionChange whenever its prop identity
    // changes (SelectionListenerInner effect). An inline arrow would re-fire on
    // every parent re-render with the still-selected store elements and
    // re-open the panel right after the close button cleared it.
    const handleSelectionChange = useCallback(({ nodes, edges }) => {
        setSelectedElement(nodes[0] || edges[0] || null);
    }, []);

    // Closing the edit panel must also deselect in the controlled nodes/edges:
    // adoption syncs the empty selection back into the RF store, clearing the
    // canvas highlight and letting re-clicking the same step reopen the panel.
    const closeEditPanel = useCallback(() => {
        setSelectedElement(null);
        setEditNodes(nds => nds.some(node => node.selected)
            ? nds.map(node => (node.selected ? { ...node, selected: false } : node))
            : nds);
        setEditEdges(eds => eds.some(edge => edge.selected)
            ? eds.map(edge => (edge.selected ? { ...edge, selected: false } : edge))
            : eds);
    }, [setEditNodes, setEditEdges]);

    const onNodeDragStop = useCallback((event, node) => {
        if (protectedWorkflow || mode !== 'edit' || !node || node.type !== 'agentNode' || !rfInstance) return;

        const allNodes = rfInstance.getNodes();
        const targetNode = allNodes.find(n => {
            if (n.id === node.id || n.type !== 'agentNode') return false;
            const { x, y } = n.position;
            const width = n.measured?.width || n.width || 260;
            const height = n.measured?.height || n.height || 110;

            const midX = node.position.x + (node.measured?.width || node.width || 260) / 2;
            const midY = node.position.y + (node.measured?.height || node.height || 110) / 2;

            return (
                midX >= x &&
                midX <= x + width &&
                midY >= y &&
                midY <= y + height
            );
        });

        if (targetNode) {
            if (roleMode && targetNode.data.type === 'SelfLoop') {
                setCanvasError(t('workflow.roleCanvas.selfLoop'));
                return;
            }
            setEditNodes((nds) => {
                const sourceNode = nds.find(n => n.id === node.id);
                if (!sourceNode) return nds;

                const subtasksToMove = sourceNode.data.subtasks || [];
                const updatedNodes = nds.filter(n => n.id !== node.id).map(n => {
                    if (n.id === targetNode.id) {
                        const mergedSubtasks = [...(n.data.subtasks || []), ...subtasksToMove];
                        return {
                            ...n,
                            data: { ...n.data, subtasks: mergedSubtasks },
                            height: 80 + mergedSubtasks.length * 55
                        };
                    }
                    return n;
                });
                return updatedNodes;
            });

            setEditEdges((eds) => eds.filter(e => e.source !== node.id && e.target !== node.id));
            if (selectedElement?.id === node.id) setSelectedElement(null);
            setIsDirty(true);
        }
    }, [mode, rfInstance, setEditNodes, setEditEdges, selectedElement, protectedWorkflow, roleMode, t]);

    const onConnect = useCallback((params) => {
        if (protectedWorkflow) return;
        const newEdge = {
            ...params,
            type: 'custom',
            data: { condition: '' },
            animated: true,
            markerEnd: { type: MarkerType.ArrowClosed, color: isDark ? '#3b82f6' : '#2563eb' },
            style: { strokeWidth: 3, stroke: isDark ? '#3b82f6' : '#2563eb' }
        };
        setEditEdges((eds) => addEdge(newEdge, eds));
        setIsDirty(true);
    }, [setEditEdges, isDark, protectedWorkflow]);

    const onReconnect = useCallback((oldEdge, connection) => {
        if (protectedWorkflow) return;
        setEditEdges(edges => reconnectEdge(oldEdge, connection, edges));
        setIsDirty(true);
    }, [protectedWorkflow, setEditEdges]);

    const onDrop = useCallback((event) => {
        event.preventDefault();
        if (protectedWorkflow) return;
        const rawData = event.dataTransfer.getData('application/agent-template');
        if (!rawData || !rfInstance) return;

        try {
            const templateData = JSON.parse(rawData);
            if ((templateData.binding === 'role') !== roleMode) {
                setCanvasError(t('workflow.roleCanvas.mixed'));
                return;
            }
            const newSubtask = roleMode ? createRoleTask(templateData, displayCatalog) : {
                agent: templateData.agent, skill: templateData.skill,
                skillsList: templateData.skillsList || [], description: templateData.description, status: 'pending',
            };
            const position = screenToFlowPosition({ x: event.clientX, y: event.clientY });

            // Search for nodes under the release location and attempt to merge them
            const allNodes = rfInstance.getNodes();
            const targetNode = allNodes.find(node => {
                if (node.type !== 'agentNode') return false;
                const { x, y } = node.position;
                const width = node.measured?.width || node.width || 200;
                const height = node.measured?.height || node.height || 110;
                return (
                    position.x >= x &&
                    position.x <= x + width &&
                    position.y >= y &&
                    position.y <= y + height
                );
            });

            if (targetNode) {
                if (roleMode && targetNode.data.type === 'SelfLoop') {
                    setCanvasError(t('workflow.roleCanvas.selfLoop'));
                    return;
                }
                // Merge into existing steps
                setEditNodes((nds) => nds.map(n => {
                    if (n.id === targetNode.id) {
                        const currentSubtasks = n.data.subtasks || [];
                        const newSubtasks = [
                            ...currentSubtasks,
                            newSubtask
                        ];
                        return {
                            ...n,
                            data: {
                                ...n.data,
                                subtasks: newSubtasks
                            },
                            height: 100 + newSubtasks.length * 60
                        };
                    }
                    return n;
                }));
            } else {
                // Create a new step
                const usedStepIds = new Set(editNodes.map(n => n.id));
                let nextIndex = 1;
                while (usedStepIds.has(`step${nextIndex}`)) {
                    nextIndex += 1;
                }
                const newId = `step${nextIndex}`;
                const newNode = {
                    id: newId,
                    type: 'agentNode',
                    position,
                    data: {
                        ...templateData,
                        label: newId,
                        subtasks: [newSubtask],
                        status: 'pending',
                        name: newId,
                        type: 'AllSuccess',
                        editable: true,
                        isDark,
                    },
                    width: 200,
                    height: 100 + 1 * 60
                };
                setEditNodes((nds) => nds.concat(newNode));
            }
            setIsDirty(true);
            setCanvasError('');
        } catch (error) {
            setCanvasError(t('workflow.roleCanvas.invalidDrop'));
        }
    }, [editNodes, screenToFlowPosition, setEditNodes, isDark, t, rfInstance, protectedWorkflow, roleMode, displayCatalog]);

    const displayNodes = useMemo(() => decorateRoleNodes(mode === 'view' ? viewPositionNodes : editNodes, displayCatalog),
        [mode, viewPositionNodes, editNodes, displayCatalog]);
    const displayEdges = mode === 'view' ? viewPositionEdges : editEdges;
    const viewDetailNode = viewSelectedElement && (
        displayNodes.find(node => node.id === viewSelectedElement.node.id) ?? viewSelectedElement.node
    );
    return (
        <div ref={containerRef} className={`h-full w-full relative overflow-hidden select-none transition-colors duration-300 ${themeClasses.container}`}>
            <ReactFlow
                nodes={displayNodes}
                edges={displayEdges}
                nodeTypes={nodeTypes}
                edgeTypes={edgeTypes}
                onNodesChange={mode === 'edit' ? onNodesChangeWithDirty : onViewNodesChange}
                onEdgesChange={mode === 'edit' ? onEdgesChangeWithDirty : onViewEdgesChange}
                onConnect={mode === 'edit' ? onConnect : undefined}
                onReconnect={mode === 'edit' ? onReconnect : undefined}
                onNodeDragStop={(e, n) => { onNodeDragStop(e, n); setIsDirty(true); }}
                onDrop={mode === 'edit' ? onDrop : undefined}
                onDragOver={mode === 'edit' ? (e) => { e.preventDefault(); e.dataTransfer.dropEffect = 'move'; } : undefined}
                onSelectionChange={mode === 'edit' ? handleSelectionChange : undefined}
                onNodeClick={(e, n) => {
                    if (mode === 'view') {
                        e.stopPropagation();
                        selectViewNode(n);
                    }
                }}
                onPaneClick={() => {
                    if (mode === 'view') {
                        setViewSelectedNodeId(null);
                        setViewSelectedElement(null);
                        if (onSelectChange) onSelectChange(null);
                    }
                }}
                nodesConnectable={mode === 'edit' && !protectedWorkflow}
                edgesReconnectable={mode === 'edit' && !protectedWorkflow}
                nodesDraggable={true}
                elementsSelectable={true}
                multiSelectionKeyCode={['Shift', 'Control', 'Meta']}
                selectionKeyCode="Shift"
                onBeforeDelete={mode === 'edit' ? onBeforeDelete : undefined}
                onInit={setRfInstance}
                colorMode={isDark ? 'dark' : 'light'}
                fitView
                fitViewOptions={{ padding: 0.1 }}
                proOptions={{ hideAttribution: true }}
                connectionRadius={50}

                defaultEdgeOptions={{
                    type: 'custom',
                    animated: true,
                    style: { strokeWidth: 3 },
                }}
            >
                <Background color={themeClasses.gridColor} gap={20} variant="dots" />
                {catalogUnavailable && <p role="status" className="absolute bottom-24 left-4 z-40 rounded-xl bg-amber-50 text-amber-800 border border-amber-200 p-3 text-sm">{t('workflow.catalogUnavailable')}</p>}
                <Controls showInteractive={mode === 'edit'} position="bottom-left" />
            </ReactFlow>

            {mode === 'view' && (
                <div className="absolute bottom-6 left-1/2 -translate-x-1/2 z-5 pointer-events-none">
                    <div className="pointer-events-auto">
                        <ToolbarLite isDark={isDark} onFitView={() => fitView({ padding: 0.2, duration: 800 })} />
                    </div>
                </div>
            )}

            {mode === 'view' && (
                <div
                    className={`absolute right-4 top-4 bottom-4 z-40 pointer-events-none flex flex-col min-h-0 transform ${viewSelectedElement ? 'opacity-100' : 'translate-x-10 opacity-0'} ${panelResizing ? '' : 'transition-all duration-300'}`}
                    style={{ width: viewPanelWidth }}
                >
                    {viewSelectedElement && (
                        <div
                            className="pointer-events-auto absolute -left-3 top-0 bottom-0 w-6 flex items-center justify-center cursor-col-resize group/resize"
                            onPointerDown={handlePanelPointerDown}
                            onPointerMove={handlePanelPointerMove}
                            onPointerUp={handlePanelPointerUp}
                            onDoubleClick={() => setViewPanelWidth(DEFAULT_VIEW_PANEL_WIDTH)}
                            title={t('workflow.panel.resizeHint')}
                        >
                            <span className={`h-14 w-1 rounded-full transition-all duration-150 group-hover/resize:scale-y-125 group-active/resize:scale-y-150 ${isDark ? 'bg-zinc-600/70 group-hover/resize:bg-blue-400' : 'bg-slate-300 group-hover/resize:bg-blue-500'}`} />
                        </div>
                    )}
                    <div className={`pointer-events-auto flex-1 flex flex-col backdrop-blur-md border rounded-2xl overflow-hidden ${themeClasses.panel}`}>
                        {viewSelectedElement && (
                            <WorkflowViewDetails
                                isDark={isDark}
                                selected={{
                                    ...viewSelectedElement,
                                    node: viewDetailNode,
                                    onSelectSubtask: (subtaskIndex) => selectViewNode(viewSelectedElement.node, subtaskIndex),
                                }}
                                onClose={() => {
                                    setViewSelectedElement(null);
                                    setViewSelectedNodeId(null);
                                    if (onSelectChange) onSelectChange(null);
                                }}
                            />
                        )}
                    </div>
                </div>
            )}

            {mode === 'edit' && (
                <>
                    <div className="absolute top-6 left-1/2 -translate-x-1/2 z-50 pointer-events-none">
                        <div className="pointer-events-auto">
                            <Toolbar isDark={isDark} nodes={editNodes} edges={editEdges} workflowId={workflowId} workflowName={workflowName} workflowDescription={workflowDescription} workflowMetadata={workflowMetadata} roleMode={roleMode} protectedWorkflow={protectedWorkflow} catalog={displayCatalog} designSteps={designSteps} onCancel={handleCancel} onClear={() => { if (protectedWorkflow) return; setEditNodes(initialEditNodes); setEditEdges([]); setIsDirty(true); }} onFitView={() => fitView({ padding: 0.4, duration: 800 })} onSaveSuccess={handleSaveSuccess} />
                        </div>
                    </div>
                    <div className="absolute left-1/2 -translate-x-1/2 bottom-8 h-auto z-40 pointer-events-none flex items-center min-h-0">
                        <div className={`pointer-events-auto flex items-center backdrop-blur-md border rounded-[2rem] overflow-hidden transition-all shadow-2xl ${themeClasses.panel}`}>
                            {!protectedWorkflow && (roleMode ? <RoleSidebar catalog={displayCatalog} isDark={isDark} /> : <Sidebar isDark={isDark} />)}
                            {protectedWorkflow && <p role="note" className="px-5 py-3 text-sm">{t(mixedWorkflow ? 'workflow.roleProtection'
                                : catalogLoading ? 'common.loading' : catalogEmpty ? 'workflow.roleCanvas.emptyCatalog' : 'workflow.roleEditUnavailable')}</p>}
                        </div>
                    </div>
                    <div className={`absolute justify-center right-4 top-4 bottom-4 w-80 z-40 pointer-events-none flex flex-col min-h-0 transition-all duration-300 transform ${selectedElement ? 'translate-x-0 opacity-100' : 'translate-x-10 opacity-0'}`}>
                        <div className={`pointer-events-auto flex flex-col backdrop-blur-md border rounded-2xl overflow-hidden ${themeClasses.panel}`}>
                            {selectedElement && (
                                <PropertyPanel readOnly={protectedWorkflow} roleMode={roleMode} isDark={isDark} selectedElement={selectedElement} nodes={displayNodes} edges={editEdges} setNodes={(nds) => { if (protectedWorkflow) return; setEditNodes(nds); setIsDirty(true); }} setEdges={(eds) => { if (protectedWorkflow) return; setEditEdges(eds); setIsDirty(true); }} onDelete={onDeleteSelected} setPhenomenon={setPhenomenon} onClose={closeEditPanel} catalog={displayCatalog} onRoleTaskContentChange={handleRoleTaskContentChange} />
                            )}
                        </div>
                    </div>
                    {canvasError && <button type="button" role="alert" onClick={() => setCanvasError('')}
                        className="absolute top-24 left-4 z-50 rounded-lg border border-red-300 bg-red-50 text-red-800 p-3 text-sm">{canvasError}</button>}
                    {showExitConfirm && (
                        <div className={`fixed inset-0 z-[10000] flex items-center justify-center p-4 bg-slate-900/40 dark:bg-zinc-950/60 backdrop-blur-md`}>
                            <div className={`relative w-full max-w-sm p-6 rounded-[2rem] border shadow-2xl ${isDark ? 'bg-zinc-900 border-zinc-700/50 text-zinc-100' : 'bg-white border-slate-200 text-slate-900'}`}>
                                <h3 className="text-lg font-black mb-3">{t('workflow.exit.title')}</h3>
                                <p className={`text-sm mb-6 ${isDark ? 'text-zinc-400' : 'text-slate-500'}`}>{t('workflow.exit.desc')}</p>
                                <div className="flex gap-4">
                                    <button onClick={() => setShowExitConfirm(false)} className={`flex-1 py-3 text-sm font-bold rounded-2xl transition-all ${isDark ? 'hover:bg-zinc-800 text-zinc-400' : 'hover:bg-slate-100 text-slate-500'}`}>{t('common.cancel')}</button>
                                    <button onClick={onCancel} className={`flex-1 py-3 text-sm font-black rounded-2xl transition-all shadow-lg ${isDark ? 'bg-zinc-100 text-zinc-950 hover:bg-white' : 'bg-slate-900 text-white hover:bg-slate-800'}`}>{t('common.confirm')}</button>
                                </div>
                            </div>
                        </div>
                    )}
                </>
            )}
        </div>
    );
};
const UnifiedWorkflow = ({
    mode = 'view',
    isDark = false,
    nodes = [],
    edges = [],
    isLoading = false,
    loadingMessage,
    onSelectChange,
    visible = true,
    importedNodes,
    importedEdges,
    workflowId,
    workflowName,
    workflowDescription,
    workflowMetadata,
    newWorkflowBinding,
    onCancel,
    onSaveSuccess,
    onDirtyChange
}) => {
    const { t } = useTranslation();

    const sourceNodes = mode === 'view' ? nodes : importedNodes || [];
    const containsRoles = hasRoleTasks(workflowMetadata) || hasRoleTasks(sourceNodes);
    const binding = newWorkflowBinding ?? 'instance';
    const newWorkflow = !workflowId && !workflowMetadata?.id && !sourceNodes.some(node => node.type === 'agentNode');
    const roleMode = containsRoles || (newWorkflow && binding === 'role');
    const version = workflowMetadata?.catalog_version || sourceNodes.find(node => node.data?.catalogVersion)?.data.catalogVersion;
    const { catalog, unavailable, loading: catalogLoading } = useRoleCatalog(version, roleMode, { allowLatest: newWorkflow });
    const effectiveMetadata = useMemo(() => newWorkflow && roleMode && catalog
        ? { ...workflowMetadata, catalog_version: catalog.catalog_version, source: 'graph_editor' }
        : workflowMetadata, [newWorkflow, roleMode, catalog, workflowMetadata]);

    if (mode === 'view' && isLoading) {
        return <WorkflowLoader isDark={isDark} loadingMessage={loadingMessage} />;
    }

    if (mode === 'view' && !isLoading && nodes.length === 0) {
        return (
            <div className="w-full h-full min-h-[300px] flex flex-col items-center justify-center p-8 bg-zinc-50/50 dark:bg-zinc-800/20 rounded-[2rem] border-2 border-dashed border-zinc-200 dark:border-zinc-700/50 transition-all duration-300">
                <div className="w-20 h-20 mb-6 rounded-3xl bg-white dark:bg-zinc-800/80 shadow-md flex items-center justify-center border border-zinc-100 dark:border-zinc-700/50">
                    <Layers className="w-10 h-10 text-zinc-300 dark:text-zinc-600" strokeWidth={1.5} />
                </div>
                <h3 className="text-lg font-black text-zinc-600 dark:text-zinc-300 mb-2 tracking-tight">{t('workflow_empty.title')}</h3>
                <p className="text-sm text-zinc-400 dark:text-zinc-500 max-w-sm text-center leading-relaxed">
                    {t('workflow_empty.desc')}
                </p>
            </div>
        );
    }

    const baseBg = isDark ? "bg-[#0f172a]" : "bg-[#f8fafc]";
    const editWrapperClass = visible
        ? `absolute inset-0 z-[50] translate-y-0 opacity-100 transition-all duration-300 ${baseBg}`
        : `absolute inset-0 z-[-1] translate-y-4 opacity-0 pointer-events-none transition-all duration-300 ${baseBg}`;

    return (
        <div className={mode === 'edit' ? editWrapperClass : "w-full h-full min-h-[300px]"}>
            <ReactFlowProvider>
                <FlowInner
                    mode={mode}
                    isDark={isDark}
                    viewNodes={nodes}
                    viewEdges={edges}
                    onSelectChange={onSelectChange}
                    importedNodes={importedNodes}
                    importedEdges={importedEdges}
                    workflowId={workflowId}
                    workflowName={workflowName}
                    workflowDescription={workflowDescription}
                    workflowMetadata={effectiveMetadata}
                    displayCatalog={catalog}
                    catalogUnavailable={unavailable}
                    catalogLoading={catalogLoading}
                    roleMode={roleMode}
                    onCancel={onCancel}
                    onSaveSuccess={onSaveSuccess}
                    onDirtyChange={onDirtyChange}
                />
            </ReactFlowProvider>
        </div>
    );
};

export default UnifiedWorkflow;
