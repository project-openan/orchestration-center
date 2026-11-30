// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// SPDX-License-Identifier: Apache-2.0

// The workflow YAML view renders dump(currentWf?.rawText || {}) with js-yaml (index.jsx). These snapshots pin that
// text, so a js-yaml upgrade that changes what users see fails here instead of in the browser.
import {readFileSync} from 'node:fs';
import {resolve} from 'node:path';
import {describe, expect, it} from 'vitest';
import {dump} from 'js-yaml';

const PSOP = resolve(__dirname, '../../../../database/seed_data/psop/IG1526A_AN_L4_Wireless_Energy_Efficiency_Optimization_Solution_Package.json');

describe('workflow YAML view (js-yaml dump)', () => {
    it('renders an empty workflow', () => {
        expect(dump({})).toBe('{}\n');
    });

    it('renders a seed PSOP', () => {
        const psop = JSON.parse(readFileSync(PSOP, 'utf8'));
        expect(dump(psop)).toMatchSnapshot();
    });

    it('renders the values a workflow can carry', () => {
        expect(dump({
            name: '无线节能优化',
            description: 'line one\nline two\n  indented\n',
            looksLikeOtherTypes: ['1', '1.0', '0x1F', '1e3', 'yes', 'no', 'null', '~', 'true', '2026-11-30'],
            specialStarts: [': colon', '- dash', '#hash', '@at', '*star', '&amp', '!bang', '%pct', '|pipe', '>gt'],
            numbers: [0, 1.5, -3, 123456789012345],
            empty: {list: [], map: {}, value: null},
            nested: {a: {b: {c: {d: [1, {e: 'f'}]}}}},
        })).toMatchSnapshot();
    });
});
