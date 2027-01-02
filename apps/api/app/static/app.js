const API_BASE = '/api/v1';
const activeTasks = {}; // contentId -> { title: string, label: string, step: string }
let activeBannerContentId = null;

function getAssetUrl(path) {
    if (!path) return '';
    let clean = path.replace(/\\/g, '/');
    if (clean.includes('data/assets/')) {
        clean = clean.split('data/assets/')[1];
    } else if (clean.includes('assets/')) {
        clean = clean.split('assets/')[1];
    } else if (clean.startsWith('/')) {
        clean = clean.substring(1);
    }
    return '/assets/' + clean;
}

function switchTab(linkEl, tabName) {
    document.querySelectorAll('.sidebar nav a').forEach(a => a.classList.remove('active'));
    if (linkEl) {
        linkEl.classList.add('active');
    } else {
        const navEl = document.getElementById(`nav-${tabName}`);
        if (navEl) navEl.classList.add('active');
    }

    const views = ['dashboard', 'qwen', 'channels', 'studio', 'ideas', 'pipeline', 'videos', 'scenes', 'assets', 'overlay', 'merge', 'longform', 'series', 'settings'];
    views.forEach(v => {
        const el = document.getElementById(`view-${v}`);
        if (el) {
            el.style.display = (v === tabName) ? 'block' : 'none';
        }
    });

    if (tabName === 'dashboard') {
        fetchPipeline();
        if (typeof refreshQwenRuntimeMonitor === 'function') refreshQwenRuntimeMonitor();
    } else if (tabName === 'qwen') {
        if (typeof refreshQwenRuntimeMonitor === 'function') refreshQwenRuntimeMonitor(true);
        if (typeof loadQwenMonitorHistory === 'function') loadQwenMonitorHistory();
    } else if (tabName === 'channels') {
        loadChannelsView();
    } else if (tabName === 'studio') {
        loadStudioView();
    } else if (tabName === 'pipeline') {
        loadInspectorView();
    } else if (tabName === 'ideas') {
        loadIdeasView();
    } else if (tabName === 'videos') {
        loadVideosView();
    } else if (tabName === 'scenes') {
        loadSceneEditorView();
    } else if (tabName === 'assets') {
        loadAssetsLibraryView();
    } else if (tabName === 'overlay') {
        loadOverlayView();
    } else if (tabName === 'merge') {
        loadMergeView();
    } else if (tabName === 'longform') {
        loadLongformView();
    } else if (tabName === 'series') {
        loadSeriesView();
    }
}

async function loadAvailableModels() {
    try {
        const res = await fetch(`${API_BASE}/ideas/available-models`);
        if (!res.ok) return;
        const models = await res.json();
        
        ['modelResearch', 'modelScript', 'modelScene'].forEach(id => {
            const el = document.getElementById(id);
            if (!el) return;
            el.innerHTML = '';
            models.forEach(m => {
                const opt = document.createElement('option');
                opt.value = m;
                opt.innerText = m;
                el.appendChild(opt);
            });
        });
    } catch(e) {
        console.error("Failed to load available models", e);
    }
}
loadAvailableModels();

async function loadAudioOptions() {
    try {
        const res = await fetch(`${API_BASE}/content/audio-options`);
        if (!res.ok) return;
        const opts = await res.json();

        ['ideaMusicStyle', 'hitlMusicStyle', 'channelMusicStyle'].forEach(id => {
            const el = document.getElementById(id);
            if (!el) return;
            const prev = el.value;
            el.innerHTML = '';
            (opts.music_styles || []).forEach(st => {
                const o = document.createElement('option');
                o.value = st.id;
                o.innerText = st.label;
                el.appendChild(o);
            });
            (opts.custom_tracks || []).forEach(fname => {
                const o = document.createElement('option');
                o.value = `custom:${fname}`;
                o.innerText = `Custom Track: ${fname}`;
                el.appendChild(o);
            });
            if (prev && Array.from(el.options).some(o => o.value === prev)) {
                el.value = prev;
            }
        });

        ['ideaVoiceName', 'hitlVoiceName', 'channelVoiceName'].forEach(id => {
            const el = document.getElementById(id);
            if (!el || !Array.isArray(opts.voices)) return;
            const prev = el.value;
            el.innerHTML = '';
            opts.voices.forEach(v => {
                const o = document.createElement('option');
                o.value = v.id;
                o.innerText = v.label;
                el.appendChild(o);
            });
            if (prev && Array.from(el.options).some(o => o.value === prev)) {
                el.value = prev;
            }
        });
    } catch (e) {
        console.error('Failed to load audio options', e);
    }
}
loadAudioOptions();

function _parseMusicChoice(val) {
    if (val && val.startsWith('custom:')) {
        return { music_style: 'auto', music_track: val.slice(7) };
    }
    return { music_style: val || 'auto', music_track: null };
}

function _musicOptionValue(meta) {
    if (!meta || typeof meta !== 'object') return 'auto';
    if (meta.music_track) return `custom:${meta.music_track}`;
    return meta.music_style || 'auto';
}

function updateBannerStatus(contents) {
    const banner = document.getElementById('pipeline-status-banner');
    const textEl = document.getElementById('pipeline-status-text');
    const killBtn = document.getElementById('pipeline-banner-kill-btn');
    if (!banner || !textEl) return;

    const activeKeys = Object.keys(activeTasks);
    if (activeKeys.length > 0) {
        const firstKey = activeKeys[0];
        const task = activeTasks[firstKey];
        activeBannerContentId = firstKey;
        textEl.innerText = `${task.title ? `"${task.title}"` : 'Video'}: ${task.step || 'Processing via Durable Worker...'}`;
        banner.style.display = 'inline-flex';
        if (killBtn) killBtn.style.display = 'inline-flex';
    } else if (Array.isArray(contents)) {
        const activeContent = contents.find(c => !['idea', 'planning', 'awaiting_approval', 'approved', 'completed', 'failed', 'cancelled'].includes(c.status));
        if (activeContent) {
            const badge = getStageBadge(activeContent.status);
            const pct = resolveContentProgress(activeContent, badge) || 50;
            const detail = activeContent.stage_detail ? ` · ${activeContent.stage_detail}` : '';
            activeBannerContentId = activeContent.id;
            textEl.innerText = `"${activeContent.title || 'Video'}": ${badge.label}${detail} (${pct}%)`;
            banner.style.display = 'inline-flex';
            if (killBtn) killBtn.style.display = 'inline-flex';
        } else {
            activeBannerContentId = null;
            banner.style.display = 'none';
            if (killBtn) killBtn.style.display = 'none';
        }
    } else {
        activeBannerContentId = null;
        banner.style.display = 'none';
        if (killBtn) killBtn.style.display = 'none';
    }
}

function toggleModal(id) {
    const modal = document.getElementById(id);
    if (!modal) return;
    if (modal.classList.contains('active')) {
        modal.classList.remove('active');
        setTimeout(() => { modal.style.display = 'none'; }, 300);
    } else {
        modal.style.display = 'flex';
        void modal.offsetWidth; // force reflow
        modal.classList.add('active');
    }
}

async function fetchPipeline() {
    try {
        const res = await fetch(`${API_BASE}/content/`);
        const contents = await res.json();
        
        document.getElementById('stat-ideas').innerText = contents.length;
        document.getElementById('stat-production').innerText = contents.filter(c => !['completed', 'approved', 'failed', 'cancelled', 'idea'].includes(c.status)).length;
        document.getElementById('stat-completed').innerText = contents.filter(c => ['completed', 'approved', 'awaiting_approval'].includes(c.status)).length;
        
        renderKanban(contents);
    } catch (e) {
        console.error("Failed to fetch pipeline", e);
    }
}

function getStageBadge(status) {
    const map = {
        'idea': { label: '💡 Idea', color: 'rgba(255,255,255,0.1)', text: '#a0a5b5' },
        'planning': { label: '💡 Planning', color: 'rgba(255,255,255,0.1)', text: '#a0a5b5' },
        'researching': { label: '🔬 Researching', color: 'rgba(108, 92, 231, 0.2)', text: '#a29bfe', spin: true, percent: 6 },
        'strategizing': { label: '🎯 Strategizing', color: 'rgba(108, 92, 231, 0.2)', text: '#a29bfe', spin: true, percent: 12 },
        'scripting': { label: '📝 Scriptwriting', color: 'rgba(108, 92, 231, 0.2)', text: '#a29bfe', spin: true, percent: 18 },
        'planning_scenes': { label: '🎬 Scene Planning', color: 'rgba(162, 155, 254, 0.2)', text: '#a29bfe', spin: true, percent: 24 },
        'generating_assets': { label: '🎨 Generating Media', color: 'rgba(253, 203, 110, 0.2)', text: '#fdcb6e', spin: true, percent: 30 },
        'media': { label: '🎨 Media Assets', color: 'rgba(253, 203, 110, 0.2)', text: '#fdcb6e', spin: true, percent: 30 },
        'rendering_video': { label: '⚡ Rendering Video', color: 'rgba(253, 203, 110, 0.25)', text: '#fdcb6e', spin: true, percent: 35 },
        'assembly': { label: '⚡ Assembling Video', color: 'rgba(253, 203, 110, 0.25)', text: '#fdcb6e', spin: true, percent: 89 },
        'quality_check': { label: '🔍 Quality Scoring', color: 'rgba(0, 206, 201, 0.2)', text: '#00cec9', spin: true, percent: 95 },
        'awaiting_approval': { label: '👁️ Ready for Review', color: 'rgba(0, 184, 148, 0.25)', text: '#00b894', percent: 100 },
        'approved': { label: '✅ Approved', color: 'rgba(0, 184, 148, 0.25)', text: '#00b894', percent: 100 },
        'completed': { label: '✅ Completed', color: 'rgba(0, 184, 148, 0.25)', text: '#00b894', percent: 100 },
        'failed': { label: '❌ Failed', color: 'rgba(214, 48, 49, 0.25)', text: '#ff7675', percent: 0 },
        'cancelled': { label: '🛑 Stopped', color: 'rgba(255, 118, 117, 0.2)', text: '#ff7675', percent: 0 }
    };
    return map[status] || { label: status || 'Pending', color: 'rgba(255,255,255,0.1)', text: '#fff' };
}

function resolveContentProgress(content, badge) {
    if (content && typeof content.progress_percent === 'number' && content.progress_percent > 0) {
        return Math.max(0, Math.min(100, content.progress_percent));
    }
    return (badge && typeof badge.percent === 'number') ? badge.percent : 0;
}

function renderKanban(contents) {
    const cols = {
        'planning': document.getElementById('col-planning'),
        'scripting': document.getElementById('col-scripting'),
        'media': document.getElementById('col-media'),
        'assembly': document.getElementById('col-assembly')
    };
    
    Object.values(cols).forEach(col => { if(col) col.innerHTML = ''; });
    
    contents.forEach(content => {
        let colId = 'planning';
        const s = content.status || 'idea';

        const hasActiveJob = ['queued', 'dispatching', 'running', 'resuming'].includes(content.active_job_status);

        // Clear optimistic activeTasks state once backend settles into non-active terminal/idle state
        if (activeTasks[content.id] && !hasActiveJob && (!['idea', 'planning'].includes(s) || ['awaiting_approval', 'approved', 'completed', 'failed', 'cancelled'].includes(s))) {
            delete activeTasks[content.id];
        }
        
        if (['researching', 'strategizing', 'scripting', 'planning_scenes'].includes(s)) colId = 'scripting';
        if (['generating_assets', 'media', 'rendering_video', 'assembly'].includes(s)) colId = 'media';
        if (['quality_check', 'awaiting_approval', 'approved', 'completed'].includes(s)) colId = 'assembly';
        if (s === 'failed' || s === 'cancelled') colId = 'planning'; // Keep failed/stopped in column 1 for easy retry
        
        const card = document.createElement('div');
        card.className = 'task-card';
        card.style.position = 'relative';
        
        const taskState = activeTasks[content.id];
        const badge = getStageBadge(s);
        const safeTitle = escapeHtml(content.title || '');

        let actionBtn = '';
        if (taskState || hasActiveJob) {
            const activeLabel = taskState
                ? (taskState.label || 'Processing')
                : (content.active_job_status === 'running' ? 'Processing...' : 'Queued in Queue');
            actionBtn = `
                <div style="display: flex; gap: 8px; width: 100%;">
                    <button class="btn-sm btn-action" disabled style="flex: 1; background: rgba(108, 92, 231, 0.3); border: 1px solid rgba(162, 155, 254, 0.4); font-weight: 600;"><i class="ri-loader-4-line spin" style="color: #00b894;"></i> ${activeLabel}</button>
                    <button class="btn-sm" onclick="killPipeline('${content.id}', '${safeTitle}')" style="padding: 6px 10px; background: rgba(214, 48, 49, 0.25); border: 1px solid rgba(255, 118, 117, 0.5); color: #ff7675; border-radius: 8px; font-weight: 700; cursor: pointer; display: inline-flex; align-items: center; gap: 4px;" title="Kill running pipeline"><i class="ri-stop-circle-fill"></i> Kill</button>
                </div>`;
        } else if (['idea', 'planning'].includes(s)) {
            actionBtn = `<button class="btn-sm btn-action" style="background: linear-gradient(135deg, #6c5ce7, #a29bfe);" onclick="runPipelineWorker('${content.id}')"><i class="ri-play-circle-fill"></i> Run Pipeline</button>`;
        } else if (s === 'failed' || s === 'cancelled') {
            actionBtn = `<button class="btn-sm btn-action" style="background: ${s === 'cancelled' ? 'rgba(253, 203, 110, 0.25); color: #fdcb6e; border: 1px solid rgba(253, 203, 110, 0.4)' : 'rgba(214, 48, 49, 0.8)'};" onclick="resumePipelineWorker('${content.id}')"><i class="ri-refresh-line"></i> Retry / Resume</button>`;
        } else if (['awaiting_approval', 'approved', 'completed'].includes(s)) {
            actionBtn = `<button class="btn-sm btn-action" style="background: linear-gradient(135deg, #00b894, #00cec9);" onclick="openHitlInspector('${content.id}')"><i class="ri-eye-line"></i> Inspect & Review</button>`;
        } else {
            // Actively processing in worker queue
            actionBtn = `
                <div style="display: flex; gap: 8px; width: 100%;">
                    <button class="btn-sm btn-action" disabled style="flex: 1; background: rgba(108, 92, 231, 0.25); color: #a29bfe;"><i class="ri-loader-4-line spin"></i> Processing...</button>
                    <button class="btn-sm" onclick="killPipeline('${content.id}', '${safeTitle}')" style="padding: 6px 10px; background: rgba(214, 48, 49, 0.25); border: 1px solid rgba(255, 118, 117, 0.5); color: #ff7675; border-radius: 8px; font-weight: 700; cursor: pointer; display: inline-flex; align-items: center; gap: 4px;" title="Kill running pipeline"><i class="ri-stop-circle-fill"></i> Kill</button>
                </div>`;
        }

        const pct = resolveContentProgress(content, badge);
        let progressBar = '';
        if (pct > 0 && pct < 100) {
            const stageLabel = content.stage_detail ? escapeHtml(content.stage_detail) : badge.label;
            progressBar = `
                <div style="margin-bottom: 12px;">
                    <div style="display: flex; justify-content: space-between; font-size: 10px; color: var(--text-muted); margin-bottom: 4px; gap: 6px;">
                        <span style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">${stageLabel}</span>
                        <span style="flex-shrink: 0; font-weight: 600;">${pct}%</span>
                    </div>
                    <div style="width: 100%; background: rgba(255,255,255,0.06); height: 4px; border-radius: 2px; overflow: hidden;">
                        <div style="width: ${pct}%; background: linear-gradient(90deg, #6c5ce7, #00b894); height: 100%; transition: width 0.4s ease;"></div>
                    </div>
                </div>
            `;
        }

        const durationBadge = content.target_duration
            ? `<span class="tag" style="background: rgba(0, 206, 201, 0.15); color: #00cec9;">${content.target_duration}s</span>`
            : '';
        const channelBadge = content.channel_name
            ? `<span class="tag" style="background: rgba(108, 92, 231, 0.2); color: #a29bfe;">📺 ${escapeHtml(content.channel_name)}</span>`
            : '';
        const meta = (content.metadata_json && typeof content.metadata_json === 'object') ? content.metadata_json : {};
        const quotePreview = meta.selected_quote
            ? `<div style="margin: 6px 0 8px; padding: 6px 9px; border-left: 2px solid #fdcb6e; background: rgba(253,203,110,0.07); border-radius: 6px; font-size: 11px; color: #f4f4f5; line-height: 1.35;">"${escapeHtml(meta.selected_quote)}"${meta.selected_author ? ` <span style="color:#d4d4d8;font-style:italic;">— ${escapeHtml(meta.selected_author)}</span>` : ''}</div>`
            : '';

        card.innerHTML = `
            <div class="card-tags" style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; gap: 6px; flex-wrap: wrap;">
                <div style="display: flex; gap: 6px; align-items: center; flex-wrap: wrap;">
                    <span class="tag tag-platform">${content.platform || 'Shorts'}</span>
                    ${durationBadge}
                    ${channelBadge}
                </div>
                <span class="tag" style="background: ${badge.color}; color: ${badge.text}; display: inline-flex; align-items: center; gap: 4px;">
                    ${badge.spin ? '<i class="ri-loader-4-line spin"></i>' : ''} ${badge.label}
                </span>
            </div>
            ${progressBar}
            <div class="card-title">${escapeHtml(content.title)}</div>
            ${quotePreview}
            <div class="card-desc">${escapeHtml(content.description || 'No description provided.')}</div>
            <div class="card-actions" style="margin-top: 12px; display: flex; gap: 8px; align-items: center;">
                <div style="flex: 1; min-width: 0; display: flex;">${actionBtn}</div>
                <button class="btn-sm" onclick="deleteContent('${content.id}', '${safeTitle}')"
                    style="padding: 7px 10px; background: rgba(255, 118, 117, 0.1); border: 1px solid rgba(255, 118, 117, 0.3); color: #ff7675; border-radius: 8px; cursor: pointer; display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0;"
                    title="Delete Video &amp; Assets (DB &amp; Disk)">
                    <i class="ri-delete-bin-line"></i>
                </button>
            </div>
        `;
        
        if (cols[colId]) {
            cols[colId].appendChild(card);
        }
    });
    
    Object.keys(cols).forEach(k => {
        const countEl = document.getElementById(`count-${k}`);
        if(countEl && cols[k]) countEl.innerText = cols[k].children.length;
    });

    updateBannerStatus(contents);
}

async function runPipelineWorker(contentId) {
    activeTasks[contentId] = { label: 'Queued', step: 'Enqueued to Redis worker queue...' };
    updateBannerStatus();
    try {
        const res = await fetch(`${API_BASE}/content/${contentId}/pipeline`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ content_id: contentId, resume: true })
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        await fetchPipeline();
    } catch (e) {
        console.error("Failed to enqueue pipeline job:", e);
        delete activeTasks[contentId];
        updateBannerStatus();
    }
}

async function resumePipelineWorker(contentId) {
    activeTasks[contentId] = { label: 'Resuming', step: 'Resuming pipeline execution...' };
    updateBannerStatus();
    try {
        const res = await fetch(`${API_BASE}/content/${contentId}/resume`, { method: 'POST' });
        if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            throw new Error(err.detail || `HTTP ${res.status}`);
        }
        await fetchPipeline();
        if (typeof loadInspectorView === 'function' && document.getElementById('view-pipeline')?.style.display !== 'none') {
            await loadInspectorView();
            if (typeof inspectContent === 'function' && _inspectorContentId === contentId) {
                await inspectContent(contentId);
            }
        }
    } catch (e) {
        console.error("Failed to resume pipeline job:", e);
        delete activeTasks[contentId];
        updateBannerStatus();
        alert(`Failed to resume pipeline: ${e.message}`);
    }
}

async function killPipeline(contentId, title = '') {
    if (!contentId) return;
    const label = title ? `"${title}"` : 'this pipeline';
    if (!confirm(`Stop / kill ${label} right now?\n\nAny active agent or Wan 2.2 render step will halt immediately and release GPU VRAM.`)) return;
    try {
        delete activeTasks[contentId];
        const res = await fetch(`${API_BASE}/content/${contentId}/cancel`, { method: 'POST' });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        await fetchPipeline();
        if (typeof loadInspectorView === 'function' && document.getElementById('view-pipeline')?.style.display !== 'none') {
            loadInspectorView();
        }
    } catch (e) {
        console.error("Failed to kill pipeline job:", e);
        alert("Failed to stop pipeline: " + e.message);
    }
}

async function killActivePipeline() {
    if (!activeBannerContentId) return;
    await killPipeline(activeBannerContentId);
}

async function loadIdeasView() {
    const grid = document.getElementById('ideas-grid');
    if (!grid) return;
    grid.innerHTML = `<div style="grid-column: 1/-1; color: var(--text-muted); padding: 20px;"><i class="ri-loader-4-line spin"></i> Loading ideas library...</div>`;

    try {
        const res = await fetch(`${API_BASE}/ideas/`);
        const ideas = await res.json();
        grid.innerHTML = '';

        if (ideas.length === 0) {
            grid.innerHTML = `
                <div class="glass" style="grid-column: 1/-1; padding: 40px; text-align: center;">
                    <i class="ri-lightbulb-line" style="font-size: 48px; color: #a29bfe; margin-bottom: 12px; display: block;"></i>
                    <h3 style="margin-bottom: 8px;">No Content Ideas Yet</h3>
                    <p style="color: var(--text-muted); font-size: 14px; margin-bottom: 20px;">Create your first content idea to start generating automated videos.</p>
                    <button class="btn btn-primary" onclick="toggleModal('ideaModal')"><i class="ri-add-line"></i> Create New Idea</button>
                </div>
            `;
            return;
        }

        ideas.forEach(idea => {
            const card = document.createElement('div');
            card.className = 'glass';
            card.style.padding = '24px';
            card.style.borderRadius = '16px';
            card.innerHTML = `
                <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px;">
                    <span class="tag tag-platform">${idea.platform || 'Shorts'}</span>
                    <div style="display:flex;gap:6px;align-items:center;">
                        ${idea.comfyui_path ? `<span class="tag" style="background:rgba(0,206,201,0.15);color:#00cec9;font-size:10px;" title="${escapeHtml(idea.comfyui_path)}">🎛️ ComfyUI</span>` : ''}
                        <span style="font-size: 11px; color: var(--text-muted);">${idea.content_type || 'General'}</span>
                    </div>
                </div>
                <h3 style="font-size: 16px; font-weight: 600; margin-bottom: 8px;">${escapeHtml(idea.title)}</h3>
                <p style="font-size: 13px; color: var(--text-muted); margin-bottom: 20px; line-height: 1.5;">${escapeHtml(idea.description || 'No description provided.')}</p>
                <div style="display: flex; gap: 10px;">
                    <button class="btn-sm btn-action" style="flex: 1; background: linear-gradient(135deg, #00b894, #00cec9);" onclick="launchIdeaE2E('${idea.id}', '${escapeHtml(idea.title)}', '${escapeHtml(idea.description)}', '${idea.platform}')">
                        <i class="ri-rocket-line"></i> Launch Video E2E
                    </button>
                </div>
            `;
            grid.appendChild(card);
        });
    } catch (e) {
        grid.innerHTML = `<div style="color: #ff7675; padding: 20px;">Failed to load ideas library: ${e}</div>`;
    }
}

async function launchIdeaE2E(ideaId, title, description, platform) {
    try {
        const contentRes = await fetch(`${API_BASE}/content/`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({idea_id: ideaId, title: title, description: description, platform: platform})
        });
        if (!contentRes.ok) throw new Error("Failed to create content from idea");
        const content = await contentRes.json();
        
        switchTab(document.getElementById('nav-dashboard'), 'dashboard');
        await runPipelineWorker(content.id);
    } catch (e) {
        console.error("Launch E2E from Idea error:", e);
    }
}

// ── Videos gallery state ──────────────────────────────────────────────────
let _allVideos = [];          // raw data from API, never mutated
let _videosStatusFilter = 'all';

async function loadVideosView() {
    const grid = document.getElementById('videos-grid');
    if (!grid) return;
    grid.innerHTML = `<div style="grid-column:1/-1;color:var(--text-muted);padding:20px;">
        <i class="ri-loader-4-line spin"></i> Loading videos gallery...</div>`;

    try {
        await loadChannelsCache();
        const res = await fetch(`${API_BASE}/content/videos`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        _allVideos = await res.json();
        _updateTabCounts();
        filterVideos();
    } catch (e) {
        grid.innerHTML = `<div style="color:#ff7675;padding:20px;">Failed to load videos: ${e.message}</div>`;
    }
}

function _updateTabCounts() {
    const counts = { all: _allVideos.length };
    for (const v of _allVideos) {
        counts[v.status] = (counts[v.status] || 0) + 1;
    }
    for (const [key, n] of Object.entries(counts)) {
        const el = document.getElementById(`vcount-${key}`);
        if (el) el.textContent = n ? ` (${n})` : '';
    }
}

function setVideosTab(btn, status) {
    _videosStatusFilter = status;
    document.querySelectorAll('.videos-tab-btn').forEach(b => {
        const active = b === btn;
        b.style.background = active ? 'rgba(162,155,254,0.15)' : 'rgba(255,255,255,0.04)';
        b.style.border = active ? '1px solid rgba(162,155,254,0.5)' : '1px solid rgba(255,255,255,0.1)';
        b.style.color = active ? '#a29bfe' : 'var(--text-muted)';
        b.style.fontWeight = active ? '600' : '400';
    });
    filterVideos();
}

function filterVideos() {
    const search = (document.getElementById('videosSearch')?.value || '').toLowerCase().trim();
    const sort   = document.getElementById('videosSort')?.value || 'newest';
    const channelFilter = document.getElementById('videosChannelFilter')?.value || 'all';

    let list = _allVideos.filter(v => {
        if (_videosStatusFilter !== 'all' && v.status !== _videosStatusFilter) return false;
        if (channelFilter !== 'all') {
            if (channelFilter === '__none__' && v.channel_id) return false;
            if (channelFilter !== '__none__' && v.channel_id !== channelFilter) return false;
        }
        if (search && !(
            (v.title || '').toLowerCase().includes(search) ||
            (v.hook  || '').toLowerCase().includes(search) ||
            (v.channel_name || '').toLowerCase().includes(search)
        )) return false;
        return true;
    });

    list = [...list].sort((a, b) => {
        if (sort === 'oldest')     return new Date(a.created_at) - new Date(b.created_at);
        if (sort === 'score_desc') return (b.quality_score || 0) - (a.quality_score || 0);
        if (sort === 'score_asc')  return (a.quality_score || 0) - (b.quality_score || 0);
        return new Date(b.created_at) - new Date(a.created_at); // newest
    });

    _renderVideosGrid(list);
}

async function copyTextWithFeedback(text, btnEl) {
    if (!text) return;
    try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
            await navigator.clipboard.writeText(text);
        } else {
            const ta = document.createElement('textarea');
            ta.value = text;
            ta.style.position = 'fixed';
            ta.style.opacity = '0';
            document.body.appendChild(ta);
            ta.select();
            document.execCommand('copy');
            document.body.removeChild(ta);
        }
        if (btnEl) {
            const orig = btnEl.innerHTML;
            btnEl.innerHTML = '<i class="ri-check-line"></i> Copied!';
            setTimeout(() => { btnEl.innerHTML = orig; }, 1800);
        }
    } catch (err) {
        alert('Copy failed: ' + err.message);
    }
}

function playVideoFromGallery(videoId) {
    const item = _allVideos.find(x => x.id === videoId);
    if (!item || !item.video_path) return;
    playVideoDirect(getAssetUrl(item.video_path), item.title || 'Video Preview');
}

function deleteVideoFromGallery(videoId) {
    const item = _allVideos.find(x => x.id === videoId);
    deleteContent(videoId, item?.title || 'this video');
}

function copyVideoCaption(videoId, btnEl) {
    const item = _allVideos.find(x => x.id === videoId);
    if (!item || !item.social_caption) return;
    copyTextWithFeedback(item.social_caption, btnEl);
}

function _buildVideoCardHtml(v) {
    const statusMeta = {
        awaiting_approval: { label: 'Awaiting Review', color: '#fdcb6e', bg: 'rgba(253,203,110,0.12)' },
        approved:          { label: 'Approved',         color: '#00b894', bg: 'rgba(0,184,148,0.12)'   },
        published:         { label: 'Published',        color: '#00cec9', bg: 'rgba(0,206,201,0.12)'   },
        completed:         { label: 'Completed',        color: '#a29bfe', bg: 'rgba(162,155,254,0.12)' },
    };
    const videoUrl = getAssetUrl(v.video_path);
    const sm = statusMeta[v.status] || { label: v.status, color: '#a29bfe', bg: 'rgba(162,155,254,0.1)' };
    const score = v.quality_score != null ? Math.round(v.quality_score) : null;
    const dateStr = v.created_at ? new Date(v.created_at).toLocaleDateString('en-US', { month: 'short', day: 'numeric' }) : '';
    const dur = v.video_duration ? `${Math.round(v.video_duration)}s` : '';
    const hook = v.hook ? escapeHtml(v.hook.slice(0, 90)) + (v.hook.length > 90 ? '…' : '') : '';
    const chLabel = v.channel_name ? `<span style="padding:2px 8px;border-radius:100px;font-size:10px;background:rgba(108,92,231,0.2);color:#a29bfe;">📺 ${escapeHtml(v.channel_name)}</span>` : '';

    return `
    <div class="glass" style="border-radius:18px;padding:0;overflow:hidden;border:1px solid rgba(255,255,255,0.07);transition:transform 0.15s,box-shadow 0.15s;"
         onmouseover="this.style.transform='translateY(-3px)';this.style.boxShadow='0 12px 32px rgba(0,0,0,0.4)'"
         onmouseout="this.style.transform='';this.style.boxShadow=''">
        <div style="position:relative;background:#000;height:220px;overflow:hidden;cursor:pointer;"
             onclick="playVideoFromGallery('${v.id}')">
            <video src="${videoUrl}#t=0.5" style="width:100%;height:100%;object-fit:cover;" preload="metadata"></video>
            <div style="position:absolute;inset:0;background:rgba(0,0,0,0.35);opacity:0;transition:opacity 0.2s;display:flex;align-items:center;justify-content:center;"
                 onmouseover="this.style.opacity='1'" onmouseout="this.style.opacity='0'">
                <div style="width:52px;height:52px;border-radius:50%;background:linear-gradient(135deg,#00b894,#00cec9);display:flex;align-items:center;justify-content:center;box-shadow:0 6px 20px rgba(0,184,148,0.5);">
                    <i class="ri-play-fill" style="font-size:24px;color:#fff;margin-left:3px;"></i>
                </div>
            </div>
            ${dur ? `<span style="position:absolute;bottom:8px;right:8px;padding:2px 8px;background:rgba(0,0,0,0.7);border-radius:6px;font-size:11px;color:#fff;font-weight:600;">${dur}</span>` : ''}
            ${score != null ? `<span style="position:absolute;top:8px;right:8px;padding:3px 10px;background:rgba(0,0,0,0.75);border-radius:100px;font-size:11px;font-weight:700;color:#fdcb6e;">⭐ ${score}</span>` : ''}
        </div>
        <div style="padding:14px 16px 16px;">
            <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px;gap:6px;flex-wrap:wrap;">
                <span style="padding:3px 10px;border-radius:100px;font-size:11px;font-weight:700;color:${sm.color};background:${sm.bg};">${sm.label}</span>
                ${chLabel}
                <div style="display:flex;align-items:center;gap:8px;margin-left:auto;">
                    <span style="font-size:11px;color:var(--text-muted);">${v.platform || ''}</span>
                    <span style="font-size:11px;color:var(--text-muted);">${dateStr}</span>
                </div>
            </div>
            <h3 style="font-size:14px;font-weight:700;margin-bottom:${hook ? '6px' : '12px'};line-height:1.35;color:#fff;">
                ${escapeHtml(v.title || 'Untitled')}
            </h3>
            ${hook ? `<p style="font-size:12px;color:var(--text-muted);margin-bottom:8px;line-height:1.5;font-style:italic;">"${hook}"</p>` : ''}
            ${v.social_caption ? `
            <details style="margin-bottom:10px;background:rgba(0,206,201,0.06);border:1px solid rgba(0,206,201,0.2);border-radius:8px;padding:6px 9px;">
                <summary style="cursor:pointer;font-size:11px;font-weight:600;color:#00cec9;display:flex;align-items:center;justify-content:space-between;list-style:none;">
                    <span><i class="ri-chat-quote-line"></i> Post Caption &amp; Hashtags</span>
                    <span style="font-size:10px;opacity:0.8;">Preview</span>
                </summary>
                <pre style="white-space:pre-wrap;font-family:inherit;font-size:11px;color:#e5e7eb;margin:6px 0 0;line-height:1.4;max-height:140px;overflow-y:auto;">${escapeHtml(v.social_caption)}</pre>
            </details>` : ''}
            <div style="display:flex;gap:8px;">
                <button onclick="playVideoFromGallery('${v.id}')"
                    style="flex:1;padding:7px;font-size:12px;border-radius:9px;border:none;background:linear-gradient(135deg,#00b894,#00cec9);color:#fff;font-weight:600;cursor:pointer;display:flex;align-items:center;justify-content:center;gap:5px;">
                    <i class="ri-play-fill"></i> Play
                </button>
                ${v.social_caption ? `
                <button onclick="copyVideoCaption('${v.id}', this)"
                    style="padding:7px 11px;font-size:12px;border-radius:9px;border:1px solid rgba(0,206,201,0.35);background:rgba(0,206,201,0.12);color:#00cec9;font-weight:600;cursor:pointer;display:flex;align-items:center;gap:4px;"
                    title="Copy Post Caption &amp; Hashtags">
                    <i class="ri-file-copy-line"></i> Caption
                </button>` : ''}
                <button onclick="switchTab(document.getElementById('nav-pipeline'),'pipeline');inspectContent('${v.id}')"
                    style="padding:7px 11px;font-size:12px;border-radius:9px;border:1px solid rgba(162,155,254,0.3);background:rgba(162,155,254,0.1);color:#a29bfe;cursor:pointer;display:flex;align-items:center;gap:4px;"
                    title="Open in Inspector">
                    <i class="ri-search-eye-line"></i>
                </button>
                <a href="${videoUrl}" download="${(v.title || 'video').replace(/[^a-zA-Z0-9]/g,'_')}.mp4"
                    style="padding:7px 11px;font-size:12px;border-radius:9px;border:1px solid rgba(255,255,255,0.12);background:rgba(255,255,255,0.06);color:#fff;text-decoration:none;display:flex;align-items:center;gap:4px;"
                    title="Download MP4">
                    <i class="ri-download-line"></i>
                </a>
                ${v.status === 'awaiting_approval' ? `
                <button onclick="openHitlInspector('${v.id}')"
                    style="padding:7px 11px;font-size:12px;border-radius:9px;border:1px solid rgba(253,203,110,0.3);background:rgba(253,203,110,0.1);color:#fdcb6e;cursor:pointer;"
                    title="Review &amp; Approve">
                    <i class="ri-checkbox-circle-line"></i>
                </button>` : ''}
                <button onclick="deleteVideoFromGallery('${v.id}')"
                    style="padding:7px 11px;font-size:12px;border-radius:9px;border:1px solid rgba(255,118,117,0.3);background:rgba(255,118,117,0.1);color:#ff7675;cursor:pointer;display:flex;align-items:center;"
                    title="Delete Video &amp; Assets">
                    <i class="ri-delete-bin-line"></i>
                </button>
            </div>
        </div>
    </div>`;
}

function _renderVideosGrid(list) {
    const grid = document.getElementById('videos-grid');
    if (!grid) return;

    if (list.length === 0) {
        const msg = _allVideos.length === 0
            ? 'No generated videos yet. Use Auto-Create or Channels to get started.'
            : 'No videos match your filter.';
        grid.innerHTML = `
            <div class="glass" style="grid-column:1/-1;padding:40px;text-align:center;">
                <i class="ri-video-line" style="font-size:48px;color:#a29bfe;display:block;margin-bottom:12px;"></i>
                <p style="color:var(--text-muted);font-size:14px;margin-bottom:20px;">${msg}</p>
                ${_allVideos.length === 0 ? '<button class="btn btn-primary" onclick="switchTab(document.getElementById(\'nav-dashboard\'),\'dashboard\')"><i class="ri-rocket-fill"></i> Go to Dashboard</button>' : ''}
            </div>`;
        return;
    }

    const groupByChannel = document.getElementById('videosGroupByChannel')?.checked !== false;
    const hasChannels = list.some(v => v.channel_id || v.channel_name);
    if (!groupByChannel || !hasChannels) {
        grid.innerHTML = list.map(_buildVideoCardHtml).join('');
        return;
    }

    const groups = new Map();
    for (const v of list) {
        const key = v.channel_id || '__none__';
        const label = v.channel_name || 'Standalone Videos';
        if (!groups.has(key)) groups.set(key, { channelId: v.channel_id, label, items: [] });
        groups.get(key).items.push(v);
    }

    grid.innerHTML = Array.from(groups.values()).map(g => {
        const zipBtn = g.channelId
            ? `<a href="${API_BASE}/channels/${g.channelId}/download-zip" style="padding: 6px 12px; border-radius: 8px; border: 1px solid rgba(0,206,201,0.4); background: rgba(0,206,201,0.12); color: #00cec9; font-size: 12px; font-weight: 600; text-decoration: none; display: inline-flex; align-items: center; gap: 5px;">
                    <i class="ri-folder-zip-line"></i> Download Channel ZIP (${g.items.length})
               </a>`
            : '';
        return `
        <div style="grid-column: 1 / -1; margin-bottom: 12px;">
            <div style="display: flex; align-items: center; justify-content: space-between; padding: 10px 14px; margin-bottom: 14px; border-radius: 12px; background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.08);">
                <div style="display: flex; align-items: center; gap: 10px;">
                    <i class="ri-tv-2-line" style="color: #a29bfe; font-size: 18px;"></i>
                    <strong style="font-size: 15px; color: #fff;">${escapeHtml(g.label)}</strong>
                    <span style="font-size: 12px; color: var(--text-muted);">${g.items.length} video(s)</span>
                </div>
                ${zipBtn}
            </div>
            <div style="display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: 20px;">
                ${g.items.map(_buildVideoCardHtml).join('')}
            </div>
        </div>`;
    }).join('');
}

async function deleteContent(contentId, title) {
    const confirmMsg = title
        ? `Are you sure you want to permanently delete "${title}" from the database and delete its generated video/image/audio files on this machine?`
        : "Permanently delete this content item from the database and delete its generated files on this machine?";
    if (!confirm(confirmMsg)) return false;

    try {
        const res = await fetch(`${API_BASE}/content/${contentId}`, { method: 'DELETE' });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json().catch(() => ({}));
        if (typeof activeTasks !== 'undefined') {
            delete activeTasks[contentId];
        }
        if (typeof fetchPipeline === 'function') fetchPipeline();
        if (typeof loadVideosView === 'function') loadVideosView();
        if (typeof loadInspectorView === 'function') loadInspectorView();
        if (typeof addLogLine === 'function') {
            addLogLine(`[System] Deleted "${title || contentId}" (${data.deleted_files ?? 0} file(s) removed from disk).`, 'system');
        }
        return true;
    } catch (e) {
        alert("Failed to delete content: " + e.message);
        return false;
    }
}

async function deleteAllVideos() {
    if (!confirm("⚠️ Permanently delete ALL generated videos from the database AND wipe all generated video/thumbnail/subtitle files from this machine?")) return;
    try {
        const res = await fetch(`${API_BASE}/content/videos`, { method: 'DELETE' });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json().catch(() => ({}));
        if (typeof fetchPipeline === 'function') fetchPipeline();
        if (typeof loadVideosView === 'function') loadVideosView();
        if (typeof loadInspectorView === 'function') loadInspectorView();
        alert(`Deleted ${data.deleted_contents ?? 0} video item(s) from the database and ${data.deleted_files ?? 0} file(s) from disk.`);
    } catch (e) {
        alert("Failed to delete videos: " + e.message);
    }
}

async function resetAllData() {
    if (!confirm("⚠️ Are you sure you want to permanently clear all database entries, ideas, and generated video assets? This cannot be undone.")) return;
    try {
        const res = await fetch(`${API_BASE}/ideas/reset/`, { method: 'DELETE' });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        alert("All generated data, database records, and media files have been cleaned up!");
        if (typeof fetchPipeline === 'function') fetchPipeline();
        if (typeof loadVideosView === 'function') loadVideosView();
        if (typeof loadInspectorView === 'function') loadInspectorView();
        switchTab(document.getElementById('nav-dashboard'), 'dashboard');
    } catch (e) {
        alert("Reset failed: " + e.message);
    }
}

function onIdeaTypeChange(typeVal) {
    const enableVoiceEl = document.getElementById('ideaEnableVoice');
    const enableTextEl = document.getElementById('ideaEnableText');
    const visualStyleEl = document.getElementById('ideaVisualStyle');
    const durationEl = document.getElementById('ideaDuration');
    if (typeVal === 'Quote Reel') {
        if (enableVoiceEl) enableVoiceEl.checked = false;
        if (enableTextEl) enableTextEl.checked = true;
        if (visualStyleEl && !visualStyleEl.value) visualStyleEl.value = 'dark_monochrome_epic';
        if (durationEl && !durationEl.value) {
            durationEl.value = '5';
            onIdeaDurationChange('5');
        }
    } else {
        if (enableVoiceEl) enableVoiceEl.checked = true;
        if (enableTextEl) enableTextEl.checked = false;
        if (visualStyleEl && visualStyleEl.value === 'dark_monochrome_epic') visualStyleEl.value = '';
    }
}

function onIdeaDurationChange(val) {
    const customEl = document.getElementById('ideaCustomDuration');
    if (!customEl) return;
    customEl.style.display = (val === 'custom') ? 'block' : 'none';
    if (val === 'custom' && !customEl.value) {
        customEl.value = '10';
    }
}

function getSelectedTargetDuration() {
    const durationEl = document.getElementById('ideaDuration');
    const customEl = document.getElementById('ideaCustomDuration');
    if (!durationEl) return null;
    const raw = durationEl.value === 'custom' ? (customEl ? customEl.value : '') : durationEl.value;
    const parsed = parseInt(raw, 10);
    if (!Number.isFinite(parsed) || parsed <= 0) return null;
    return Math.max(3, Math.min(120, parsed));
}

function buildIdeaMetadata(type) {
    const visualStyleEl = document.getElementById('ideaVisualStyle');
    const visualStyle = visualStyleEl ? visualStyleEl.value : '';
    const enableVoiceEl = document.getElementById('ideaEnableVoice');
    const enableVoice = enableVoiceEl ? enableVoiceEl.checked : true;
    const enableMusicEl = document.getElementById('ideaEnableMusic');
    const enableMusic = enableMusicEl ? enableMusicEl.checked : true;
    const enableSfxEl = document.getElementById('ideaEnableSfx');
    const enableSfx = enableSfxEl ? enableSfxEl.checked : true;
    const enableTextEl = document.getElementById('ideaEnableText');
    const enableText = enableTextEl ? enableTextEl.checked : (type === 'Quote Reel');
    const musicChoiceEl = document.getElementById('ideaMusicStyle');
    const musicChoice = _parseMusicChoice(musicChoiceEl ? musicChoiceEl.value : 'auto');
    const voiceNameEl = document.getElementById('ideaVoiceName');
    const voiceName = voiceNameEl ? voiceNameEl.value : '';
    const brandHandleEl = document.getElementById('ideaBrandHandle');
    const brandHandle = brandHandleEl ? brandHandleEl.value.trim() : '';
    const comfyPathEl = document.getElementById('ideaComfyuiPath');
    const comfyPath = comfyPathEl ? comfyPathEl.value.trim() : '';
    const videoEngine = document.getElementById('ideaVideoEngine')?.value || 'wan';
    const preferComfyMusic = Boolean(document.getElementById('ideaPreferComfyMusic')?.checked ?? true);
    const targetDuration = getSelectedTargetDuration();
    const metadataJson = {
        enable_voice: enableVoice,
        enable_music: enableMusic,
        enable_sfx: enableSfx,
        enable_text: enableText,
        music_style: musicChoice.music_style,
        video_engine: videoEngine,
        music_engine: preferComfyMusic ? 'comfyui' : 'procedural',
        reel_format: type === 'Quote Reel' ? 'quote_reel' : 'standard',
    };
    if (musicChoice.music_track) metadataJson.music_track = musicChoice.music_track;
    if (voiceName) metadataJson.voice_name = voiceName;
    if (visualStyle) metadataJson.visual_style_pack = visualStyle;
    if (brandHandle) metadataJson.brand_handle = brandHandle;
    if (comfyPath) metadataJson.comfyui_path = comfyPath;
    if (targetDuration) metadataJson.target_duration = targetDuration;
    const ideaRefSheets = readRefSheetsFromForm('idea');
    if (Object.keys(ideaRefSheets).length > 0) metadataJson.reference_sheets = ideaRefSheets;
    return metadataJson;
}

document.getElementById('ideaForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    const title = document.getElementById('ideaTitle').value;
    const desc = document.getElementById('ideaDesc').value;
    const platform = document.getElementById('ideaPlatform').value;
    const type = document.getElementById('ideaType').value;
    const targetDuration = getSelectedTargetDuration();
    const metadataJson = buildIdeaMetadata(type);
    
    const channelId = document.getElementById('ideaChannelId')?.value || null;
    const videoCount = Math.max(1, Math.min(50, parseInt(document.getElementById('ideaVideoCount')?.value || '1', 10) || 1));

    if (videoCount > 1) {
        await submitEndToEnd();
        return;
    }
    
    try {
        const comfyuiPath = document.getElementById('ideaComfyuiPath')?.value.trim() || null;
        const ideaRes = await fetch(`${API_BASE}/ideas/`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({title, description: desc, platform, content_type: type, comfyui_path: comfyuiPath})
        });
        const idea = await ideaRes.json();
        
        await fetch(`${API_BASE}/content/`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({
                idea_id: idea.id,
                channel_id: channelId,
                title: idea.title,
                description: idea.description,
                platform: idea.platform,
                content_type: type,
                target_duration: targetDuration,
                metadata_json: metadataJson
            })
        });
        
        toggleModal('ideaModal');
        document.getElementById('ideaForm').reset();
        clearAllRefSheetsFor('idea');
        onIdeaTypeChange(document.getElementById('ideaType')?.value || 'Educational');
        onIdeaDurationChange('');
        fetchPipeline();
    } catch (e) {
        console.error("Error creating idea:", e);
    }
});

async function submitEndToEnd() {
    const title = document.getElementById('ideaTitle').value;
    const desc = document.getElementById('ideaDesc').value;
    const platform = document.getElementById('ideaPlatform').value;
    const type = document.getElementById('ideaType').value;
    const targetDuration = getSelectedTargetDuration();
    const metadataJson = buildIdeaMetadata(type);
    
    if (!title) {
        document.getElementById('ideaTitle').focus();
        document.getElementById('ideaTitle').style.borderColor = '#ff7675';
        setTimeout(() => { document.getElementById('ideaTitle').style.borderColor = ''; }, 2000);
        return;
    }
    
    const btn = document.getElementById('e2eCreateBtn');
    const origText = btn ? btn.innerHTML : '';
    if (btn) {
        btn.innerHTML = `<i class="ri-loader-4-line spin"></i> Enqueueing...`;
        btn.disabled = true;
    }

    const channelId = document.getElementById('ideaChannelId')?.value || null;
    const videoCount = Math.max(1, Math.min(50, parseInt(document.getElementById('ideaVideoCount')?.value || '1', 10) || 1));
    const cooldownMin = parseFloat(document.getElementById('ideaCooldownMin')?.value || '3');
    const cooldownSecs = Math.max(0, Math.round((Number.isFinite(cooldownMin) ? cooldownMin : 3) * 60));
    const mRes = document.getElementById('modelResearch')?.value;
    const mScr = document.getElementById('modelScript')?.value;
    const mScn = document.getElementById('modelScene')?.value;
    const modelOverrides = {};
    if (mRes) modelOverrides.research = mRes;
    if (mScr) modelOverrides.script = mScr;
    if (mScn) modelOverrides.scene = mScn;
    
    try {
        if (videoCount > 1) {
            let batchRes;
            if (channelId) {
                const topicHint = [title, desc].filter(Boolean).join(' — ') || null;
                batchRes = await fetch(`${API_BASE}/channels/${channelId}/generate-batch`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        count: videoCount,
                        cooldown_seconds: cooldownSecs,
                        topic_hint: topicHint,
                        comfyui_path: metadataJson.comfyui_path || null,
                        model_overrides: Object.keys(modelOverrides).length ? modelOverrides : null,
                    }),
                });
            } else {
                batchRes = await fetch(`${API_BASE}/batch`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        topic: title,
                        description: desc || null,
                        count: videoCount,
                        cooldown_seconds: cooldownSecs,
                        platforms: [platform],
                        content_type: type,
                        target_duration: targetDuration,
                        metadata_json: metadataJson,
                        model_overrides: Object.keys(modelOverrides).length ? modelOverrides : null,
                    }),
                });
            }
            if (!batchRes.ok) {
                const err = await batchRes.json().catch(() => ({}));
                throw new Error(err.detail || 'Failed to schedule batch');
            }
            const batchData = await batchRes.json();
            toggleModal('ideaModal');
            document.getElementById('ideaForm').reset();
            clearAllRefSheetsFor('idea');
            onIdeaTypeChange(document.getElementById('ideaType')?.value || 'Educational');
            onIdeaDurationChange('');
            switchTab(document.getElementById('nav-dashboard'), 'dashboard');
            fetchPipeline();
            if (typeof addLogLine === 'function') {
                addLogLine(`[Batch] Scheduled ${batchData.count} distinct videos with ${cooldownSecs}s GPU cooldown between videos.`, 'system');
            }
            return;
        }

        const comfyuiPath = document.getElementById('ideaComfyuiPath')?.value.trim() || null;
        const ideaRes = await fetch(`${API_BASE}/ideas/`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({title, description: desc, platform, content_type: type, comfyui_path: comfyuiPath})
        });
        if (!ideaRes.ok) throw new Error("Failed to create idea");
        const idea = await ideaRes.json();
        
        const contentRes = await fetch(`${API_BASE}/content/`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({
                idea_id: idea.id,
                channel_id: channelId,
                title: idea.title,
                description: idea.description,
                platform: idea.platform,
                content_type: type,
                target_duration: targetDuration,
                metadata_json: metadataJson
            })
        });
        if (!contentRes.ok) throw new Error("Failed to create content");
        const content = await contentRes.json();
        
        toggleModal('ideaModal');
        document.getElementById('ideaForm').reset();
        clearAllRefSheetsFor('idea');
        onIdeaTypeChange(document.getElementById('ideaType')?.value || 'Educational');
        onIdeaDurationChange('');
        
        switchTab(document.getElementById('nav-dashboard'), 'dashboard');
        await runPipelineWorker(content.id);
        
    } catch (e) {
        console.error("End-to-end process error:", e);
    } finally {
        if (btn) {
            btn.innerHTML = origText;
            btn.disabled = false;
        }
    }
}

function escapeHtml(str) {
    if (!str) return '';
    return str.replace(/&/g, "&amp;")
              .replace(/</g, "&lt;")
              .replace(/>/g, "&gt;")
              .replace(/"/g, "&quot;")
              .replace(/'/g, "&#039;");
}

function onSearchInput(query) {
    query = (query || '').toLowerCase().trim();
    document.querySelectorAll('.task-card').forEach(card => {
        const title = card.querySelector('.card-title')?.innerText.toLowerCase() || '';
        const desc = card.querySelector('.card-desc')?.innerText.toLowerCase() || '';
        if (title.includes(query) || desc.includes(query)) {
            card.style.display = 'block';
        } else {
            card.style.display = 'none';
        }
    });
}

// WebSocket for Terminal (auto-reconnects if the server restarts)
const wsProtocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
const wsUrl = `${wsProtocol}//${window.location.host}/api/ws/logs`;
let ws = null;
let wsReconnectDelayMs = 1000;

let unreadLogCount = 0;
let isTerminalMinimized = false;

function appendTerminalLine(agent, message, timeStr, mediaUrl = null, mediaType = null) {
    const logs = document.getElementById('terminal-logs');
    if (!logs) return;
    const line = document.createElement('div');
    line.className = 'log-line';
    if (agent === 'System') line.classList.add('system');
    if (agent === 'Worker' || agent === 'JobWorker') line.classList.add('llm');
    let html = `<span class="time">[${timeStr || new Date().toLocaleTimeString()}]</span> <span class="agent">[${escapeHtml(agent || 'System')}]</span> <span class="text">${escapeHtml(message)}</span>`;
    if (mediaUrl) {
        const safeUrl = escapeHtml(mediaUrl);
        if (mediaType === 'video') {
            html += `<div class="terminal-media"><video src="${safeUrl}" controls muted playsinline preload="metadata"></video></div>`;
        } else {
            html += `<div class="terminal-media"><a href="${safeUrl}" target="_blank" rel="noopener"><img src="${safeUrl}" alt="${escapeHtml(message)}" loading="lazy" /></a></div>`;
        }
    }
    line.innerHTML = html;
    logs.appendChild(line);
    logs.scrollTop = logs.scrollHeight;
}

function connectLogsWebSocket() {
    ws = new WebSocket(wsUrl);

    ws.onopen = function() {
        wsReconnectDelayMs = 1000;
    };

    ws.onmessage = function(event) {
        try {
            const data = JSON.parse(event.data);
            appendTerminalLine(
                data.agent || 'System',
                data.message,
                data.time,
                data.media_url || null,
                data.media_type || null
            );

            if (isTerminalMinimized) {
                unreadLogCount++;
                const unreadBadge = document.getElementById('terminal-unread-badge');
                if (unreadBadge) {
                    unreadBadge.innerText = unreadLogCount;
                    unreadBadge.style.display = 'inline-block';
                }
            }

            // Auto-refresh pipeline view on any incoming agent log event
            fetchPipeline();
        } catch (e) {
            console.error("Failed to parse log message:", event.data);
        }
    };

    ws.onclose = function() {
        setTimeout(connectLogsWebSocket, wsReconnectDelayMs);
        wsReconnectDelayMs = Math.min(wsReconnectDelayMs * 2, 10000);
    };
}

connectLogsWebSocket();

// Polling interval every 3 seconds to keep dashboard & cards 100% in sync
setInterval(fetchPipeline, 3000);

async function refreshHardwareStatus() {
    const pill = document.getElementById('hardwareStatusPill');
    const txt = document.getElementById('hardwareStatusText');
    if (!pill || !txt) return;
    try {
        const res = await fetch(`${API_BASE}/system/hardware`);
        if (!res.ok) return;
        const data = await res.json();
        const parts = [];
        if (data.gpu) {
            const capWarn = data.gpu.power_warning ? ' ⚠️' : '';
            parts.push(`${data.gpu.temp_c}°C · ${Math.round(data.gpu.power_limit_w)}W${capWarn}`);
            pill.style.borderColor = data.gpu.power_warning ? 'rgba(253, 203, 110, 0.5)' : 'rgba(0, 184, 148, 0.35)';
            pill.title = data.gpu.power_warning
                ? `${data.gpu.name}: Power limit is ${data.gpu.power_limit_w}W (>475W). Consider nvidia-smi -pl 425 to prevent PSU trips.`
                : `${data.gpu.name}: ${data.gpu.power_draw_w}W / ${data.gpu.power_limit_w}W`;
        }
        const c = data.comfyui || {};
        parts.push(c.online ? `ComfyUI ${(c.queue_running || 0) + (c.queue_pending || 0)}q` : 'ComfyUI off');
        if (data.kokoro_tts?.ready) parts.push('Kokoro ✓');
        txt.textContent = parts.join(' · ') || 'Ready';
    } catch (_) {
        // Ignore transient polling errors
    }
}
refreshHardwareStatus();
setInterval(refreshHardwareStatus, 15000);

async function loadStudioRules() {
    const pre = document.getElementById('qwenRulesPreview');
    if (!pre) return;
    try {
        const res = await fetch(`${API_BASE}/system/rules`);
        if (!res.ok) return;
        const data = await res.json();
        pre.textContent = JSON.stringify(data.rules || {}, null, 2);
    } catch (_) {}
}

async function askQwenStudioRules() {
    const inp = document.getElementById('qwenRuleInstruction');
    const st = document.getElementById('qwenRulesStatus');
    const pre = document.getElementById('qwenRulesPreview');
    const btn = document.getElementById('askQwenRulesBtn');
    const instruction = (inp?.value || '').trim();
    if (!instruction || instruction.length < 3) return;
    const orig = btn ? btn.innerHTML : '';
    if (btn) { btn.disabled = true; btn.innerHTML = '⏳ Qwen Updating...'; }
    if (st) { st.style.display = 'block'; st.style.color = '#a29bfe'; st.innerText = 'Asking local Qwen to update Studio Rules...'; }
    try {
        const res = await fetch(`${API_BASE}/system/rules/ask-qwen`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ instruction }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
        if (pre) pre.textContent = JSON.stringify(data.rules || {}, null, 2);
        if (st) { st.style.color = '#00b894'; st.innerText = `✅ ${data.summary || 'Rules updated!'} (${(data.changed_keys || []).join(', ')})`; }
        if (inp) inp.value = '';
    } catch (err) {
        if (st) { st.style.color = '#ff7675'; st.innerText = `❌ ${err.message}`; }
    } finally {
        if (btn) { btn.disabled = false; btn.innerHTML = orig; }
    }
}

async function resetStudioRules() {
    const st = document.getElementById('qwenRulesStatus');
    const pre = document.getElementById('qwenRulesPreview');
    try {
        const res = await fetch(`${API_BASE}/system/rules/reset`, { method: 'POST' });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
        if (pre) pre.textContent = JSON.stringify(data.rules || {}, null, 2);
        if (st) { st.style.display = 'block'; st.style.color = '#00b894'; st.innerText = '✅ Studio rules reset to defaults.'; }
    } catch (err) {
        if (st) { st.style.display = 'block'; st.style.color = '#ff7675'; st.innerText = `❌ ${err.message}`; }
    }
}
loadStudioRules();

function playVideoDirect(url, title = "Video Preview") {
    const player = document.getElementById('videoPlayer');
    const bigPlayBtn = document.getElementById('bigPlayBtn');
    if (!player) return;

    player.pause();
    player.src = url + (url.includes('?') ? '&' : '?') + 't=' + Date.now();
    player.muted = false;
    player.volume = 1.0;
    player.load();

    if (bigPlayBtn) bigPlayBtn.style.display = 'flex';
    toggleModal('videoModal');
}

async function playVideo(contentId) {
    try {
        const res = await fetch(`${API_BASE}/content/${contentId}/assets`);
        if (!res.ok) throw new Error("Could not fetch assets");
        const assets = await res.json();
        const videoAsset = assets.find(a => a.asset_type === 'video');
        if (!videoAsset) {
            console.warn("No video asset found.");
            return;
        }
        
        const url = getAssetUrl(videoAsset.path);
        playVideoDirect(url);
    } catch (e) {
        console.error("Error playing video:", e);
    }
}

function userStartPlay() {
    const player = document.getElementById('videoPlayer');
    const bigPlayBtn = document.getElementById('bigPlayBtn');

    if (player) {
        player.muted = false;
        player.volume = 1.0;
        const playPromise = player.play();
        if (playPromise !== undefined) {
            playPromise.then(() => {
                if (bigPlayBtn) bigPlayBtn.style.display = 'none';
            }).catch(err => {
                console.warn("Play with sound error:", err);
                player.muted = false;
                player.play();
                if (bigPlayBtn) bigPlayBtn.style.display = 'none';
            });
        }
    }
}

function closeVideoModal() {
    const player = document.getElementById('videoPlayer');
    const bigPlayBtn = document.getElementById('bigPlayBtn');
    if (player) {
        player.pause();
        player.removeAttribute('src');
        player.load();
    }
    if (bigPlayBtn) {
        bigPlayBtn.style.display = 'flex';
    }
    toggleModal('videoModal');
}

fetchPipeline();

// --- Channel Streams & Overnight Batch Scheduler ---
let _channelsCache = [];

const _CHANNEL_PRESETS = {
    motivation: {
        name: 'Motivation Channel',
        niche: 'Motivation, Stoic Mindset & Discipline',
        description: 'Dark, cinematic short-form motivation pairing timeless discipline quotes with atmospheric visuals.',
        platform: 'Shorts',
        content_type: 'Quote Reel',
        visual_style_pack: 'dark_monochrome_epic',
        target_duration: 10,
        default_cooldown_seconds: 180,
        reference_channels: [
            { name: 'Motiversity', handle_or_url: '@Motiversity', notes: 'Epic cinematic tone, high-contrast storm/warrior mood' },
            { name: 'Daily Stoic', handle_or_url: '@DailyStoic', notes: 'Timeless philosophy, concise mental strength reflections' },
        ],
    },
    funny_news: {
        name: 'Funny News (Cartoon)',
        niche: 'Satirical Funny Trending News & Cartoon Commentary',
        description: '2D animated cartoon comedy breaking down absurd current headlines with punchy comedic pacing.',
        platform: 'Shorts',
        content_type: 'Entertainment',
        visual_style_pack: 'animated_explainer_2d',
        target_duration: 30,
        default_cooldown_seconds: 180,
        reference_channels: [
            { name: 'Cartoon News Desk', handle_or_url: '@CartoonNews', notes: 'Fast satirical headline punchlines with 2D cartoon characters' },
        ],
    },
    weird_history: {
        name: 'Weird History',
        niche: 'Weird, Bizarre & Untold True History',
        description: 'Fast-paced strange true historical events with dramatic storytelling and vivid era-accurate visuals.',
        platform: 'Shorts',
        content_type: 'Educational',
        visual_style_pack: 'cinematic_documentary',
        target_duration: 30,
        default_cooldown_seconds: 180,
        reference_channels: [
            { name: 'Weird History', handle_or_url: '@WeirdHistory', notes: 'Surprising true history hooks, bizarre turning points' },
            { name: 'History Matters', handle_or_url: '@HistoryMatters', notes: 'Concise witty historical explanations' },
        ],
    },
};

function _populateChannelDropdowns() {
    const ideaSel = document.getElementById('ideaChannelId');
    if (ideaSel) {
        const prev = ideaSel.value;
        ideaSel.innerHTML = '<option value="">Standalone / No Channel</option>' + _channelsCache.map(ch =>
            `<option value="${ch.id}">📺 ${escapeHtml(ch.name)}${ch.niche ? ` (${escapeHtml(ch.niche)})` : ''}</option>`
        ).join('');
        if (prev && _channelsCache.some(c => c.id === prev)) ideaSel.value = prev;
    }

    const vidSel = document.getElementById('videosChannelFilter');
    if (vidSel) {
        const prev = vidSel.value;
        vidSel.innerHTML = '<option value="all">All Channels</option>'
            + _channelsCache.map(ch => `<option value="${ch.id}">📺 ${escapeHtml(ch.name)}</option>`).join('')
            + '<option value="__none__">Standalone Videos</option>';
        if (prev && Array.from(vidSel.options).some(o => o.value === prev)) {
            vidSel.value = prev;
        } else {
            vidSel.value = 'all';
        }
    }
}

async function loadChannelsCache() {
    try {
        const res = await fetch(`${API_BASE}/channels/`);
        if (!res.ok) return [];
        _channelsCache = await res.json();
        _populateChannelDropdowns();
        return _channelsCache;
    } catch (e) {
        console.error('Failed to load channels:', e);
        return [];
    }
}

async function loadChannelsView() {
    const grid = document.getElementById('channels-grid');
    if (!grid) return;
    grid.innerHTML = '<div style="grid-column:1/-1;color:var(--text-muted);padding:20px;"><i class="ri-loader-4-line spin"></i> Loading channels...</div>';
    await loadChannelsCache();

    if (!_channelsCache.length) {
        grid.innerHTML = `
            <div class="glass" style="grid-column:1/-1;padding:40px;text-align:center;">
                <i class="ri-tv-2-line" style="font-size:48px;color:#a29bfe;display:block;margin-bottom:12px;"></i>
                <h3 style="margin-bottom:8px;">No Channel Streams Yet</h3>
                <p style="color:var(--text-muted);font-size:14px;margin-bottom:20px;">Add channels (or click a preset above) with reference channels so ResearchAgent can generate batches of trending videos overnight.</p>
                <button class="btn btn-primary" onclick="openChannelModal(null, null)"><i class="ri-add-line"></i> Create First Channel</button>
            </div>`;
        return;
    }

    grid.innerHTML = _channelsCache.map(ch => {
        const refs = (ch.reference_channels || []).map(r =>
            `<span style="display:inline-flex;align-items:center;gap:4px;padding:3px 9px;border-radius:100px;background:rgba(162,155,254,0.14);border:1px solid rgba(162,155,254,0.28);color:#d6d0ff;font-size:11px;">
                <i class="ri-link"></i> ${escapeHtml(r.name || r.handle_or_url)}
             </span>`
        ).join(' ');
        const cooldownMin = Math.round(((ch.default_cooldown_seconds ?? 180) / 60) * 10) / 10;
        const safeName = escapeHtml(ch.name);
        return `
        <div class="glass" style="border-radius:18px;padding:20px;border:1px solid rgba(255,255,255,0.08);display:flex;flex-direction:column;gap:12px;">
            <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:10px;">
                <div>
                    <div style="font-size:17px;font-weight:700;color:#fff;">📺 ${safeName}</div>
                    <div style="font-size:12px;color:#00cec9;margin-top:2px;">${escapeHtml(ch.niche || ch.content_type || 'General')}</div>
                </div>
                <div style="display:flex;gap:6px;">
                    <button onclick="openChannelModal('${ch.id}', null)" style="padding:6px 9px;border-radius:8px;border:1px solid rgba(255,255,255,0.12);background:rgba(255,255,255,0.05);color:#fff;cursor:pointer;" title="Edit Channel">
                        <i class="ri-edit-line"></i>
                    </button>
                    <button onclick="deleteChannel('${ch.id}', '${safeName}')" style="padding:6px 9px;border-radius:8px;border:1px solid rgba(255,118,117,0.35);background:rgba(255,118,117,0.12);color:#ff7675;cursor:pointer;" title="Delete Channel">
                        <i class="ri-delete-bin-line"></i>
                    </button>
                </div>
            </div>
            ${ch.description ? `<p style="font-size:12px;color:var(--text-muted);line-height:1.45;">${escapeHtml(ch.description)}</p>` : ''}
            <div style="display:flex;gap:6px;flex-wrap:wrap;font-size:11px;">
                <span class="tag tag-platform">${escapeHtml(ch.platform || 'Shorts')}</span>
                <span class="tag" style="background:rgba(253,203,110,0.15);color:#fdcb6e;">${escapeHtml(ch.content_type || 'Educational')}</span>
                ${ch.target_duration ? `<span class="tag" style="background:rgba(0,206,201,0.15);color:#00cec9;">${ch.target_duration}s</span>` : ''}
                <span class="tag" style="background:rgba(0,184,148,0.15);color:#00b894;">❄️ ${cooldownMin}m gap</span>
                ${ch.comfyui_path ? `<span class="tag" style="background:rgba(0,206,201,0.15);color:#00cec9;" title="${escapeHtml(ch.comfyui_path)}">🎛️ ComfyUI</span>` : ''}
            </div>
            <div>
                <div style="font-size:11px;font-weight:600;color:var(--text-muted);margin-bottom:6px;">Reference Channels:</div>
                <div style="display:flex;flex-wrap:wrap;gap:6px;">${refs || '<span style="font-size:11px;color:var(--text-muted);">None saved</span>'}</div>
            </div>
            <div style="display:flex;justify-content:space-between;padding:8px 12px;border-radius:10px;background:rgba(0,0,0,0.25);font-size:12px;">
                <span>Total: <strong>${ch.total_videos || 0}</strong></span>
                <span style="color:#00b894;">Ready: <strong>${ch.ready_videos || 0}</strong></span>
                <span style="color:#a29bfe;">Active: <strong>${ch.in_production_videos || 0}</strong></span>
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:auto;">
                <button onclick="openChannelBatchModal('${ch.id}')" style="flex:1;padding:9px 12px;border-radius:10px;border:none;background:linear-gradient(135deg,#6c5ce7,#00b894);color:#fff;font-size:12px;font-weight:700;cursor:pointer;display:flex;align-items:center;justify-content:center;gap:5px;">
                    <i class="ri-moon-clear-line"></i> Create ${(ch.metadata_json && ch.metadata_json.default_batch_count) || 10} Videos
                </button>
                <button onclick="newVideoInChannel('${ch.id}')" style="padding:9px 12px;border-radius:10px;border:1px solid rgba(162,155,254,0.35);background:rgba(162,155,254,0.12);color:#a29bfe;font-size:12px;font-weight:600;cursor:pointer;">
                    + Video
                </button>
                <button onclick="openChannelVideos('${ch.id}')" style="padding:9px 12px;border-radius:10px;border:1px solid rgba(255,255,255,0.12);background:rgba(255,255,255,0.06);color:#fff;font-size:12px;cursor:pointer;" title="View Channel Videos">
                    <i class="ri-video-line"></i>
                </button>
                ${ch.ready_videos > 0 ? `<a href="${API_BASE}/channels/${ch.id}/download-zip" style="padding:9px 12px;border-radius:10px;border:1px solid rgba(0,206,201,0.4);background:rgba(0,206,201,0.12);color:#00cec9;font-size:12px;text-decoration:none;display:inline-flex;align-items:center;" title="Download Channel ZIP"><i class="ri-folder-zip-line"></i></a>` : ''}
            </div>
        </div>`;
    }).join('');
}

function onChannelTypeChange(typeVal) {
    const enableVoiceEl = document.getElementById('channelEnableVoice');
    const enableTextEl = document.getElementById('channelEnableText');
    const isQuote = typeVal === 'Quote Reel';
    if (enableVoiceEl) enableVoiceEl.checked = !isQuote;
    if (enableTextEl) enableTextEl.checked = isQuote;
}

let _pendingChannelStarterIdeas = null;

function openChannelModal(channelId, presetKey) {
    const ch = channelId ? _channelsCache.find(c => c.id === channelId) : (presetKey ? _CHANNEL_PRESETS[presetKey] : null);
    const meta = (ch && ch.metadata_json && typeof ch.metadata_json === 'object') ? ch.metadata_json : {};
    const cType = ch?.content_type || 'Educational';
    const isQuote = cType === 'Quote Reel';
    _pendingChannelStarterIdeas = Array.isArray(meta.starter_reel_ideas) ? meta.starter_reel_ideas : null;
    const aiPromptEl = document.getElementById('channelAiPrompt');
    if (aiPromptEl) aiPromptEl.value = meta.channel_prompt || '';
    const bpStatusEl = document.getElementById('channelBlueprintStatus');
    if (bpStatusEl) { bpStatusEl.style.display = 'none'; bpStatusEl.innerText = ''; }
    document.getElementById('channelEditId').value = channelId || '';
    document.getElementById('channelModalTitle').innerText = channelId ? 'Edit Channel Stream' : 'Create Channel Stream';
    document.getElementById('channelName').value = ch?.name || '';
    document.getElementById('channelNiche').value = ch?.niche || '';
    document.getElementById('channelDesc').value = ch?.description || '';
    document.getElementById('channelPlatform').value = ch?.platform || 'Shorts';
    document.getElementById('channelType').value = cType;
    document.getElementById('channelVisualStyle').value = ch?.visual_style_pack || '';
    document.getElementById('channelDuration').value = ch?.target_duration || 15;
    document.getElementById('channelBrandHandle').value = ch?.brand_handle || '';
    const chComfyEl = document.getElementById('channelComfyuiPath');
    if (chComfyEl) chComfyEl.value = ch?.comfyui_path || '';
    const defaultEngine = meta.video_engine || (ch?.comfyui_path ? 'comfyui' : 'wan');
    setVideoEngineToggle('channel', defaultEngine);
    const chComfyMusicEl = document.getElementById('channelPreferComfyMusic');
    if (chComfyMusicEl) chComfyMusicEl.checked = (meta.music_engine || 'comfyui') !== 'procedural';
    const chStatusEl = document.getElementById('channelComfyuiStatus');
    if (chStatusEl) { chStatusEl.style.display = 'none'; chStatusEl.innerText = ''; }
    const chVoiceEl = document.getElementById('channelEnableVoice');
    if (chVoiceEl) chVoiceEl.checked = (typeof meta.enable_voice === 'boolean') ? meta.enable_voice : !isQuote;
    const chMusicEl = document.getElementById('channelEnableMusic');
    if (chMusicEl) chMusicEl.checked = (typeof meta.enable_music === 'boolean') ? meta.enable_music : true;
    const chSfxEl = document.getElementById('channelEnableSfx');
    if (chSfxEl) chSfxEl.checked = (typeof meta.enable_sfx === 'boolean') ? meta.enable_sfx : true;
    const chTextEl = document.getElementById('channelEnableText');
    if (chTextEl) chTextEl.checked = (typeof meta.enable_text === 'boolean') ? meta.enable_text : isQuote;
    const chMusicStyleEl = document.getElementById('channelMusicStyle');
    if (chMusicStyleEl) {
        const targetMusicVal = _musicOptionValue(meta);
        if (Array.from(chMusicStyleEl.options).some(o => o.value === targetMusicVal)) {
            chMusicStyleEl.value = targetMusicVal;
        }
    }
    const chVoiceNameEl = document.getElementById('channelVoiceName');
    if (chVoiceNameEl && meta.voice_name && Array.from(chVoiceNameEl.options).some(o => o.value === meta.voice_name)) {
        chVoiceNameEl.value = meta.voice_name;
    }
    const batchDefaultCount = meta.default_batch_count || 10;
    const countEl = document.getElementById('channelBatchCount');
    if (countEl) countEl.value = batchDefaultCount;
    const cooldownSecs = ch?.default_cooldown_seconds ?? 180;
    document.getElementById('channelCooldownMin').value = Math.round((cooldownSecs / 60) * 10) / 10;
    document.getElementById('channelReferenceList').value = (ch?.reference_channels || []).map(r =>
        [r.name || '', r.handle_or_url || '', r.notes || ''].filter(Boolean).join(' | ')
    ).join('\n');
    const sheets = meta.reference_sheets || {};
    for (const [role, suffix] of [['hero', 'Hero'], ['villain', 'Villain'], ['environment', 'Environment']]) {
        const entry = sheets[role] || {};
        const pEl = document.getElementById(`channelSheetPath${suffix}`);
        const dEl = document.getElementById(`channelSheetDesc${suffix}`);
        const sEl = document.getElementById(`channelSheetStatus${suffix}`);
        const fEl = document.getElementById(`channelSheetFile${suffix}`);
        if (pEl) pEl.value = entry.image_path || '';
        if (dEl) dEl.value = entry.description || '';
        if (fEl) fEl.value = '';
        if (sEl) sEl.innerText = entry.image_path ? `✅ Loaded: ${entry.image_path.split(/[\\/]/).pop()}` : '';
    }
    toggleModal('channelModal');
}

async function generateChannelFromPrompt() {
    const promptEl = document.getElementById('channelAiPrompt');
    const statusEl = document.getElementById('channelBlueprintStatus');
    const btn = document.getElementById('generateChannelBlueprintBtn');
    const prompt = (promptEl?.value || '').trim();
    if (!prompt || prompt.length < 5) {
        if (statusEl) {
            statusEl.style.display = 'block';
            statusEl.style.color = '#ff7675';
            statusEl.innerText = 'Please enter a short channel prompt first (at least 5 characters).';
        }
        promptEl?.focus();
        return;
    }
    const rawRefs = (document.getElementById('channelReferenceList')?.value || '')
        .split('\n').map(l => l.trim()).filter(Boolean);
    const refSheets = readRefSheetsFromForm('channel');
    const platform = document.getElementById('channelPlatform')?.value || null;

    const origBtn = btn ? btn.innerHTML : '';
    if (btn) { btn.disabled = true; btn.innerHTML = '⏳ Designing...'; }
    if (statusEl) {
        statusEl.style.display = 'block';
        statusEl.style.color = '#a29bfe';
        statusEl.innerText = 'Qwen is designing your channel from prompt, reference links & character sheets...';
    }
    try {
        const res = await fetch(`${API_BASE}/channels/blueprint`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                prompt,
                reference_links: rawRefs,
                reference_sheets: Object.keys(refSheets).length ? refSheets : null,
                platform,
            }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);

        if (data.name) document.getElementById('channelName').value = data.name;
        if (data.niche) document.getElementById('channelNiche').value = data.niche;
        if (data.description) document.getElementById('channelDesc').value = data.description;
        if (data.platform) document.getElementById('channelPlatform').value = data.platform;
        if (data.content_type) {
            document.getElementById('channelType').value = data.content_type;
            onChannelTypeChange(data.content_type);
        }
        if (data.visual_style_pack) {
            const vsEl = document.getElementById('channelVisualStyle');
            if (vsEl && Array.from(vsEl.options).some(o => o.value === data.visual_style_pack)) {
                vsEl.value = data.visual_style_pack;
            }
        }
        if (data.target_duration) document.getElementById('channelDuration').value = data.target_duration;
        if (data.brand_handle) document.getElementById('channelBrandHandle').value = data.brand_handle;
        if (Array.isArray(data.reference_channels) && data.reference_channels.length) {
            document.getElementById('channelReferenceList').value = data.reference_channels.map(r =>
                [r.name || '', r.handle_or_url || '', r.notes || ''].filter(Boolean).join(' | ')
            ).join('\n');
        }
        _pendingChannelStarterIdeas = Array.isArray(data.starter_reel_ideas) ? data.starter_reel_ideas : null;
        if (statusEl) {
            statusEl.style.color = '#00b894';
            const ideaCount = (_pendingChannelStarterIdeas || []).length;
            const refCount = Number(data.fetched_reference_count || 0);
            const refNote = data.reference_fetch_note ? ` (${data.reference_fetch_note})` : (refCount > 0 ? ` · fetched context from ${refCount} reference link(s)` : '');
            statusEl.innerText = `✅ Channel designed by Qwen (${ideaCount} starter reel ideas${refNote}). Review fields below and click Save Channel Stream.`;
        }
    } catch (err) {
        if (statusEl) {
            statusEl.style.color = '#ff7675';
            statusEl.innerText = `❌ Qwen blueprint failed: ${err.message}`;
        }
    } finally {
        if (btn) { btn.disabled = false; btn.innerHTML = origBtn; }
    }
}

async function saveChannel(e) {
    e.preventDefault();
    const editId = document.getElementById('channelEditId').value;
    const prevChannel = editId ? _channelsCache.find(c => c.id === editId) : null;
    const rawRefs = (document.getElementById('channelReferenceList').value || '').split('\n').map(l => l.trim()).filter(Boolean);
    const reference_channels = rawRefs.map(line => {
        const parts = line.split('|').map(p => p.trim());
        return {
            name: parts[0] || line,
            handle_or_url: parts[1] || '',
            notes: parts.slice(2).join(' | '),
        };
    });
    const cooldownMin = parseFloat(document.getElementById('channelCooldownMin').value || '3');
    const defaultBatchCount = Math.max(1, Math.min(50, parseInt(document.getElementById('channelBatchCount')?.value || '10', 10) || 10));
    const durVal = parseInt(document.getElementById('channelDuration').value || '0', 10);
    const contentType = document.getElementById('channelType').value;
    const chNameVal = document.getElementById('channelName').value.trim();
    const chNicheVal = document.getElementById('channelNiche').value.trim();
    const enableVoiceVal = Boolean(document.getElementById('channelEnableVoice')?.checked ?? (contentType !== 'Quote Reel'));
    const enableTextVal = Boolean(document.getElementById('channelEnableText')?.checked ?? (contentType === 'Quote Reel'));
    const isQuoteMode = contentType === 'Quote Reel' || (!enableVoiceVal && enableTextVal && /motivat|stoic|quote|discipline|wisdom|mindset|philosoph|leader|sage/i.test(`${chNameVal} ${chNicheVal}`));
    const musicChoice = _parseMusicChoice(document.getElementById('channelMusicStyle')?.value || 'auto');
    const voiceName = document.getElementById('channelVoiceName')?.value || '';
    const extraMeta = {
        ...(prevChannel?.metadata_json && typeof prevChannel.metadata_json === 'object' ? prevChannel.metadata_json : {}),
        default_batch_count: defaultBatchCount,
        enable_voice: enableVoiceVal,
        enable_music: Boolean(document.getElementById('channelEnableMusic')?.checked ?? true),
        enable_sfx: Boolean(document.getElementById('channelEnableSfx')?.checked ?? true),
        enable_text: enableTextVal,
        music_style: musicChoice.music_style,
        video_engine: document.getElementById('channelVideoEngine')?.value || 'wan',
        music_engine: Boolean(document.getElementById('channelPreferComfyMusic')?.checked ?? true) ? 'comfyui' : 'procedural',
        reel_format: isQuoteMode ? 'quote_reel' : 'standard',
    };
    if (musicChoice.music_track) {
        extraMeta.music_track = musicChoice.music_track;
    } else {
        delete extraMeta.music_track;
    }
    if (voiceName) extraMeta.voice_name = voiceName;
    const channelAiPrompt = (document.getElementById('channelAiPrompt')?.value || '').trim();
    if (channelAiPrompt) {
        extraMeta.channel_prompt = channelAiPrompt;
    } else {
        delete extraMeta.channel_prompt;
    }
    if (Array.isArray(_pendingChannelStarterIdeas) && _pendingChannelStarterIdeas.length > 0) {
        extraMeta.starter_reel_ideas = _pendingChannelStarterIdeas;
    }
    const refSheets = {};
    for (const [role, suffix] of [['hero', 'Hero'], ['villain', 'Villain'], ['environment', 'Environment']]) {
        const imgPath = (document.getElementById(`channelSheetPath${suffix}`)?.value || '').trim();
        const desc = (document.getElementById(`channelSheetDesc${suffix}`)?.value || '').trim();
        if (imgPath || desc) {
            refSheets[role] = { image_path: imgPath, description: desc };
        }
    }
    if (Object.keys(refSheets).length > 0) {
        extraMeta.reference_sheets = refSheets;
    } else {
        delete extraMeta.reference_sheets;
    }
    const payload = {
        name: document.getElementById('channelName').value.trim(),
        niche: document.getElementById('channelNiche').value.trim() || null,
        description: document.getElementById('channelDesc').value.trim() || null,
        platform: document.getElementById('channelPlatform').value,
        content_type: contentType,
        visual_style_pack: document.getElementById('channelVisualStyle').value || null,
        target_duration: Number.isFinite(durVal) && durVal > 0 ? durVal : null,
        brand_handle: document.getElementById('channelBrandHandle').value.trim() || null,
        comfyui_path: document.getElementById('channelComfyuiPath')?.value.trim() || null,
        default_cooldown_seconds: Math.max(0, Math.round((Number.isFinite(cooldownMin) ? cooldownMin : 3) * 60)),
        reference_channels,
        metadata_json: extraMeta,
    };

    try {
        const url = editId ? `${API_BASE}/channels/${editId}` : `${API_BASE}/channels/`;
        const method = editId ? 'PUT' : 'POST';
        const res = await fetch(url, {
            method,
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            throw new Error(err.detail || `HTTP ${res.status}`);
        }
        toggleModal('channelModal');
        await loadChannelsView();
    } catch (err) {
        alert('Failed to save channel: ' + err.message);
    }
}

async function deleteChannel(channelId, name) {
    if (!confirm(`Delete channel "${name}"? Existing videos will be kept as Standalone.`)) return;
    try {
        const res = await fetch(`${API_BASE}/channels/${channelId}`, { method: 'DELETE' });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        await loadChannelsView();
        fetchPipeline();
    } catch (err) {
        alert('Failed to delete channel: ' + err.message);
    }
}

function readRefSheetsFromForm(prefix) {
    const refSheets = {};
    for (const [role, suffix] of [['hero', 'Hero'], ['villain', 'Villain'], ['environment', 'Environment']]) {
        const imgPath = (document.getElementById(`${prefix}SheetPath${suffix}`)?.value || '').trim();
        const desc = (document.getElementById(`${prefix}SheetDesc${suffix}`)?.value || '').trim();
        if (imgPath || desc) {
            refSheets[role] = { image_path: imgPath, description: desc };
        }
    }
    return refSheets;
}

function populateRefSheetsInForm(prefix, sheets) {
    const safeSheets = (sheets && typeof sheets === 'object') ? sheets : {};
    for (const [role, suffix] of [['hero', 'Hero'], ['villain', 'Villain'], ['environment', 'Environment']]) {
        const entry = safeSheets[role] || {};
        const pEl = document.getElementById(`${prefix}SheetPath${suffix}`);
        const dEl = document.getElementById(`${prefix}SheetDesc${suffix}`);
        const sEl = document.getElementById(`${prefix}SheetStatus${suffix}`);
        const fEl = document.getElementById(`${prefix}SheetFile${suffix}`);
        if (pEl) pEl.value = entry.image_path || '';
        if (dEl) dEl.value = entry.description || '';
        if (fEl) fEl.value = '';
        if (sEl) sEl.innerText = entry.image_path ? `✅ Loaded: ${entry.image_path.split(/[\\/]/).pop()}` : '';
    }
}

async function uploadRefSheetFor(prefix, role, inputEl) {
    const file = inputEl?.files?.[0];
    if (!file) return;
    const cap = role.charAt(0).toUpperCase() + role.slice(1);
    const statusEl = document.getElementById(`${prefix}SheetStatus${cap}`);
    const pathEl = document.getElementById(`${prefix}SheetPath${cap}`);
    if (statusEl) statusEl.innerText = 'Uploading reference sheet...';
    try {
        const dataUrl = await new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(reader.result);
            reader.onerror = () => reject(new Error('Failed to read file'));
            reader.readAsDataURL(file);
        });
        const res = await fetch(`${API_BASE}/channels/reference-sheet/upload`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ role, filename: file.name, data_base64: dataUrl }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
        if (pathEl) pathEl.value = data.image_path;
        if (statusEl) statusEl.innerText = `✅ Uploaded: ${data.filename}`;
    } catch (err) {
        if (statusEl) statusEl.innerText = `❌ Upload failed: ${err.message}`;
    }
}

function clearRefSheetFor(prefix, role) {
    const cap = role.charAt(0).toUpperCase() + role.slice(1);
    const pathEl = document.getElementById(`${prefix}SheetPath${cap}`);
    const descEl = document.getElementById(`${prefix}SheetDesc${cap}`);
    const statusEl = document.getElementById(`${prefix}SheetStatus${cap}`);
    const fileEl = document.getElementById(`${prefix}SheetFile${cap}`);
    if (pathEl) pathEl.value = '';
    if (descEl) descEl.value = '';
    if (statusEl) statusEl.innerText = '';
    if (fileEl) fileEl.value = '';
}

function clearAllRefSheetsFor(prefix) {
    for (const role of ['hero', 'villain', 'environment']) {
        clearRefSheetFor(prefix, role);
    }
}

async function uploadChannelRefSheet(role, inputEl) {
    return uploadRefSheetFor('channel', role, inputEl);
}

function clearChannelRefSheet(role) {
    clearRefSheetFor('channel', role);
}

async function uploadIdeaRefSheet(role, inputEl) {
    return uploadRefSheetFor('idea', role, inputEl);
}

function clearIdeaRefSheet(role) {
    clearRefSheetFor('idea', role);
}

function setVideoEngineToggle(prefix, engine) {
    const normalized = engine === 'comfyui' ? 'comfyui' : 'wan';
    const hiddenEl = document.getElementById(`${prefix}VideoEngine`);
    const wanBtn = document.getElementById(`${prefix}EngineWanBtn`);
    const comfyBtn = document.getElementById(`${prefix}EngineComfyBtn`);
    const pathEl = document.getElementById(`${prefix}ComfyuiPath`);
    if (hiddenEl) hiddenEl.value = normalized;
    if (wanBtn && comfyBtn) {
        if (normalized === 'wan') {
            wanBtn.style.background = 'rgba(162,155,254,0.28)';
            wanBtn.style.color = '#fff';
            comfyBtn.style.background = 'transparent';
            comfyBtn.style.color = 'var(--text-muted)';
        } else {
            comfyBtn.style.background = 'rgba(0,206,201,0.25)';
            comfyBtn.style.color = '#00cec9';
            wanBtn.style.background = 'transparent';
            wanBtn.style.color = 'var(--text-muted)';
        }
    }
    if (normalized === 'comfyui' && pathEl && !pathEl.value.trim()) {
        pathEl.value = 'http://127.0.0.1:8188';
    }
}

async function testComfyuiPath(inputId, statusId) {
    const inputEl = document.getElementById(inputId);
    const statusEl = document.getElementById(statusId);
    if (!statusEl) return;
    const raw = (inputEl?.value || '').trim();
    statusEl.style.display = 'block';
    statusEl.style.color = '#a29bfe';
    statusEl.innerText = 'Checking ComfyUI path & server...';
    try {
        const res = await fetch(`${API_BASE}/channels/comfyui/check`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ comfyui_path: raw || null }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
        if (data.configured && !data.path_exists) {
            statusEl.style.color = '#ff7675';
            statusEl.innerText = `❌ ${data.error || 'Configured path not found.'}`;
        } else if (data.server_reachable) {
            const models = [...(data.unets || []), ...(data.checkpoints || [])];
            const h3Tag = data.supports_minimax_h3 ? ' · MiniMax H3 Video Ready' : '';
            const modelInfo = models.length ? `Models: ${models.slice(0, 3).join(', ')}${h3Tag}` : 'No checkpoints detected yet';
            statusEl.style.color = '#00b894';
            statusEl.innerText = `✅ ComfyUI ready at ${data.base_url} (${modelInfo})`;
        } else {
            statusEl.style.color = '#fdcb6e';
            statusEl.innerText = `⚠️ ${data.error || 'Path exists; ComfyUI server not running yet.'}`;
        }
    } catch (e) {
        statusEl.style.color = '#ff7675';
        statusEl.innerText = `❌ Check failed: ${e.message}`;
    }
}

function onIdeaChannelSelected(channelId) {
    if (!channelId) return;
    const ch = _channelsCache.find(c => c.id === channelId);
    if (!ch) return;
    const meta = (ch.metadata_json && typeof ch.metadata_json === 'object') ? ch.metadata_json : {};
    if (ch.platform) document.getElementById('ideaPlatform').value = ch.platform;
    if (ch.content_type) {
        document.getElementById('ideaType').value = ch.content_type;
        onIdeaTypeChange(ch.content_type);
    }
    if (ch.visual_style_pack) document.getElementById('ideaVisualStyle').value = ch.visual_style_pack;
    if (ch.brand_handle) document.getElementById('ideaBrandHandle').value = ch.brand_handle;
    const ideaComfyEl = document.getElementById('ideaComfyuiPath');
    if (ideaComfyEl) ideaComfyEl.value = ch.comfyui_path || '';

    // Inherit saved Channel audio, voice, SFX, music & on-screen text settings
    if (typeof meta.enable_voice === 'boolean') {
        const el = document.getElementById('ideaEnableVoice');
        if (el) el.checked = meta.enable_voice;
    }
    if (typeof meta.enable_music === 'boolean') {
        const el = document.getElementById('ideaEnableMusic');
        if (el) el.checked = meta.enable_music;
    }
    if (typeof meta.enable_sfx === 'boolean') {
        const el = document.getElementById('ideaEnableSfx');
        if (el) el.checked = meta.enable_sfx;
    }
    if (typeof meta.enable_text === 'boolean') {
        const el = document.getElementById('ideaEnableText');
        if (el) el.checked = meta.enable_text;
    }
    const ideaMusicEl = document.getElementById('ideaMusicStyle');
    if (ideaMusicEl) {
        const targetMusic = _musicOptionValue(meta);
        if (Array.from(ideaMusicEl.options).some(o => o.value === targetMusic)) {
            ideaMusicEl.value = targetMusic;
        }
    }
    const ideaVoiceEl = document.getElementById('ideaVoiceName');
    if (ideaVoiceEl && meta.voice_name && Array.from(ideaVoiceEl.options).some(o => o.value === meta.voice_name)) {
        ideaVoiceEl.value = meta.voice_name;
    }
    const ideaCooldownEl = document.getElementById('ideaCooldownMin');
    if (ideaCooldownEl) {
        ideaCooldownEl.value = Math.round((((ch.default_cooldown_seconds ?? 180)) / 60) * 10) / 10;
    }
    populateRefSheetsInForm('idea', meta.reference_sheets || {});
    if (ch.target_duration) {
        const durEl = document.getElementById('ideaDuration');
        const matchingOpt = Array.from(durEl.options).some(o => o.value === String(ch.target_duration));
        if (matchingOpt) {
            durEl.value = String(ch.target_duration);
            onIdeaDurationChange(String(ch.target_duration));
        } else {
            durEl.value = 'custom';
            onIdeaDurationChange('custom');
            document.getElementById('ideaCustomDuration').value = String(ch.target_duration);
        }
    }
}

function newVideoInChannel(channelId) {
    loadChannelsCache().then(() => {
        const sel = document.getElementById('ideaChannelId');
        if (sel) sel.value = channelId;
        onIdeaChannelSelected(channelId);
        toggleModal('ideaModal');
    });
}

function openChannelVideos(channelId) {
    switchTab(document.getElementById('nav-videos'), 'videos');
    setTimeout(() => {
        const filterEl = document.getElementById('videosChannelFilter');
        if (filterEl) {
            filterEl.value = channelId;
            filterVideos();
        }
    }, 250);
}

function openChannelBatchModal(channelId) {
    const ch = _channelsCache.find(c => c.id === channelId);
    if (!ch) return;
    document.getElementById('batchChannelId').value = ch.id;
    const refsCount = (ch.reference_channels || []).length;
    document.getElementById('batchChannelSummary').innerText =
        `Channel: ${ch.name} · ${refsCount} saved reference channel(s) · Niche: ${ch.niche || ch.content_type || 'General'}`;
    document.getElementById('batchVideoCount').value = (ch.metadata_json && ch.metadata_json.default_batch_count) || 10;
    const cooldownMin = Math.round(((ch.default_cooldown_seconds ?? 180) / 60) * 10) / 10;
    document.getElementById('batchCooldownMin').value = cooldownMin;
    document.getElementById('batchTopicHint').value = '';
    toggleModal('channelBatchModal');
}

async function submitChannelBatch() {
    const channelId = document.getElementById('batchChannelId').value;
    const count = parseInt(document.getElementById('batchVideoCount').value || '10', 10);
    const cooldownMin = parseFloat(document.getElementById('batchCooldownMin').value || '3');
    const topicHint = document.getElementById('batchTopicHint').value.trim() || null;
    const btn = document.getElementById('launchChannelBatchBtn');
    const orig = btn.innerHTML;
    btn.disabled = true;
    btn.innerHTML = '<i class="ri-loader-4-line spin"></i> Researching Trends & Scheduling...';

    try {
        const res = await fetch(`${API_BASE}/channels/${channelId}/generate-batch`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                count: Math.max(1, Math.min(50, Number.isFinite(count) ? count : 10)),
                cooldown_seconds: Math.max(0, Math.round((Number.isFinite(cooldownMin) ? cooldownMin : 3) * 60)),
                topic_hint: topicHint,
            }),
        });
        if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            throw new Error(err.detail || `HTTP ${res.status}`);
        }
        const data = await res.json();
        toggleModal('channelBatchModal');
        switchTab(document.getElementById('nav-dashboard'), 'dashboard');
        fetchPipeline();
        if (typeof addLogLine === 'function') {
            addLogLine(`[Channels] Scheduled ${data.count} distinct videos for "${data.channel_name}" (${data.cooldown_seconds}s GPU cooldown between videos).`, 'system');
        }
    } catch (err) {
        alert('Failed to schedule channel batch: ' + err.message);
    } finally {
        btn.disabled = false;
        btn.innerHTML = orig;
    }
}

loadChannelsCache();

// --- Terminal Controls & Draggable Window ---
let isDraggingTerminal = false;
let dragOffsetX = 0;
let dragOffsetY = 0;

function setupDraggableTerminal() {
    const container = document.getElementById('terminal-floating-container');
    const dragHandle = document.getElementById('terminal-drag-handle');
    if (!container || !dragHandle) return;

    const minBtn = document.getElementById('terminal-min-btn');
    const maxBtn = document.getElementById('terminal-max-btn');
    const badge = document.getElementById('terminal-badge');
    const redDot = dragHandle.querySelector('.dot.red');
    const yellowDot = dragHandle.querySelector('.dot.yellow');
    const greenDot = dragHandle.querySelector('.dot.green');

    if (minBtn) minBtn.onclick = (e) => { e.stopPropagation(); minimizeTerminalWindow(); };
    if (maxBtn) maxBtn.onclick = (e) => { e.stopPropagation(); maximizeTerminalWindow(); };
    if (badge) badge.onclick = (e) => { e.stopPropagation(); restoreTerminalWindow(); };
    if (redDot) redDot.onclick = (e) => { e.stopPropagation(); minimizeTerminalWindow(); };
    if (yellowDot) yellowDot.onclick = (e) => { e.stopPropagation(); minimizeTerminalWindow(); };
    if (greenDot) greenDot.onclick = (e) => { e.stopPropagation(); maximizeTerminalWindow(); };

    dragHandle.addEventListener('mousedown', (e) => {
        if (e.target.closest('button') || e.target.closest('.dot')) return;
        if (container.classList.contains('maximized')) return;

        isDraggingTerminal = true;
        const rect = container.getBoundingClientRect();
        dragOffsetX = e.clientX - rect.left;
        dragOffsetY = e.clientY - rect.top;

        container.style.left = rect.left + 'px';
        container.style.top = rect.top + 'px';
        container.style.bottom = 'auto';
        container.style.right = 'auto';

        document.body.style.userSelect = 'none';
    });

    document.addEventListener('mousemove', (e) => {
        if (!isDraggingTerminal || container.classList.contains('maximized')) return;

        let left = e.clientX - dragOffsetX;
        let top = e.clientY - dragOffsetY;

        const maxLeft = window.innerWidth - container.offsetWidth;
        const maxTop = window.innerHeight - 40;

        left = Math.max(0, Math.min(left, maxLeft));
        top = Math.max(0, Math.min(top, maxTop));

        container.style.left = left + 'px';
        container.style.top = top + 'px';
    });

    document.addEventListener('mouseup', () => {
        if (isDraggingTerminal) {
            isDraggingTerminal = false;
            document.body.style.userSelect = '';
        }
    });
}

function minimizeTerminalWindow() {
    const container = document.getElementById('terminal-floating-container');
    const badge = document.getElementById('terminal-badge');
    if (!container) return;

    isTerminalMinimized = true;
    container.classList.add('minimized');
    container.style.display = 'none';
    if (badge) {
        badge.style.display = 'flex';
    }
}

function restoreTerminalWindow() {
    const container = document.getElementById('terminal-floating-container');
    const badge = document.getElementById('terminal-badge');
    const unreadBadge = document.getElementById('terminal-unread-badge');
    if (!container) return;

    isTerminalMinimized = false;
    container.classList.remove('minimized');
    container.style.display = 'block';
    if (badge) {
        badge.style.display = 'none';
    }
    unreadLogCount = 0;
    if (unreadBadge) {
        unreadBadge.style.display = 'none';
        unreadBadge.innerText = '0';
    }
}

function maximizeTerminalWindow() {
    const container = document.getElementById('terminal-floating-container');
    const maxIcon = document.getElementById('terminal-max-icon');
    const maxText = document.getElementById('terminal-max-text');
    if (!container) return;

    if (container.classList.contains('maximized')) {
        container.classList.remove('maximized');
        if (container.dataset.prevLeft !== undefined && container.dataset.prevLeft !== '') {
            container.style.left = container.dataset.prevLeft;
            container.style.top = container.dataset.prevTop;
            container.style.bottom = 'auto';
            container.style.right = 'auto';
        } else {
            container.style.left = '';
            container.style.top = '';
            container.style.bottom = '24px';
            container.style.right = '24px';
        }
        if (maxIcon) maxIcon.className = 'ri-checkbox-blank-line';
        if (maxText) maxText.innerText = 'Maximize';
    } else {
        container.dataset.prevLeft = container.style.left || '';
        container.dataset.prevTop = container.style.top || '';
        container.classList.add('maximized');
        if (maxIcon) maxIcon.className = 'ri-aspect-ratio-line';
        if (maxText) maxText.innerText = 'Restore';
    }
}

function clearTerminalLogs() {
    const body = document.getElementById('terminal-logs');
    if (body) {
        body.innerHTML = '<div class="log-line system"><span class="time"></span><span class="agent">[System]</span><span class="text"> Log console cleared.</span></div>';
    }
}

// --- HITL Inspector & Action Handlers ---
let currentHitlContentId = null;

async function openHitlInspector(contentId) {
    currentHitlContentId = contentId;
    toggleModal('hitlModal');

    const titleEl = document.getElementById('hitlTitle');
    const scoreEl = document.getElementById('hitlScore');
    const hookEl = document.getElementById('hitlHookText');
    const bodyEl = document.getElementById('hitlBodyText');
    const ctaEl = document.getElementById('hitlCtaText');
    const player = document.getElementById('hitlVideoPlayer');
    const audioStatusEl = document.getElementById('hitlAudioStatus');
    if (audioStatusEl) {
        audioStatusEl.style.display = 'none';
        audioStatusEl.innerText = '';
    }

    if (titleEl) titleEl.innerText = "Content Inspector";
    if (scoreEl) scoreEl.innerText = "--";
    if (hookEl) hookEl.innerText = "Loading script...";
    if (bodyEl) bodyEl.innerText = "Loading...";
    if (ctaEl) ctaEl.innerText = "Loading...";

    try {
        const [res, contentRes] = await Promise.all([
            fetch(`${API_BASE}/content/${contentId}/pipeline`),
            fetch(`${API_BASE}/content/${contentId}`),
        ]);
        if (contentRes.ok) {
            const cData = await contentRes.json();
            const meta = cData.metadata_json || {};
            const hv = document.getElementById('hitlEnableVoice');
            const hm = document.getElementById('hitlEnableMusic');
            const hs = document.getElementById('hitlEnableSfx');
            const ht = document.getElementById('hitlEnableText');
            const hStyle = document.getElementById('hitlMusicStyle');
            const hVoice = document.getElementById('hitlVoiceName');
            if (hv) hv.checked = meta.enable_voice !== undefined ? Boolean(meta.enable_voice) : (meta.reel_format !== 'quote_reel');
            if (hm) hm.checked = meta.enable_music !== undefined ? Boolean(meta.enable_music) : true;
            if (hs) hs.checked = meta.enable_sfx !== undefined ? Boolean(meta.enable_sfx) : true;
            if (ht) ht.checked = meta.enable_text !== undefined ? Boolean(meta.enable_text) : (meta.reel_format === 'quote_reel');
            if (hStyle) {
                const desiredStyle = meta.music_track ? `custom:${meta.music_track}` : (meta.music_style || 'auto');
                if (Array.from(hStyle.options).some(o => o.value === desiredStyle)) {
                    hStyle.value = desiredStyle;
                }
            }
            if (hVoice && meta.voice_name && Array.from(hVoice.options).some(o => o.value === meta.voice_name)) {
                hVoice.value = meta.voice_name;
            }
            const hCaption = document.getElementById('hitlSocialCaption');
            if (hCaption) {
                hCaption.value = cData.social_caption || meta.social_caption || '';
            }
        }
        if (res.ok) {
            const data = await res.json();
            if (titleEl) titleEl.innerText = data.title || "Content Inspector";
            if (scoreEl) scoreEl.innerText = data.quality_score !== null && data.quality_score !== undefined ? data.quality_score : "--";

            if (data.video_asset_path && player) {
                const url = getAssetUrl(data.video_asset_path);
                player.src = url + '?t=' + Date.now();
                player.load();
            }
        }

        // Fetch script details
        const scriptRes = await fetch(`${API_BASE}/content/${contentId}/scripts/latest`);
        if (scriptRes.ok) {
            const scriptData = await scriptRes.json();
            if (hookEl) hookEl.innerText = scriptData.hook || "(No hook generated)";
            if (bodyEl) bodyEl.innerText = scriptData.body || "(No body generated)";
            if (ctaEl) ctaEl.innerText = scriptData.cta || "(No CTA generated)";
        }

        // Fetch scenes details
        const scenesRes = await fetch(`${API_BASE}/content/${contentId}/scenes/`);
        if (scenesRes.ok) {
            const scenesData = await scenesRes.json();
            const scenesListEl = document.getElementById('hitlScenesList');
            if (scenesListEl) {
                scenesListEl.innerHTML = scenesData.map(sc => `
                    <div style="padding: 10px; background: rgba(0,0,0,0.3); border-radius: 8px; border: 1px solid rgba(255,255,255,0.06);">
                        <div style="display: flex; justify-content: space-between; font-size: 12px; font-weight: 700; color: #a29bfe; margin-bottom: 4px;">
                            <span>Scene ${sc.scene_number} (${sc.duration}s)</span>
                            <span>${sc.transition || 'fade'}</span>
                        </div>
                        <div style="font-size: 12px; color: #fff; margin-bottom: 4px;">🗣️ ${escapeHtml(sc.narration || '')}</div>
                        <div style="font-size: 11px; color: var(--text-muted);">🎨 Visual: ${escapeHtml(sc.visual_prompt || sc.visual_description || '')}</div>
                    </div>
                `).join('');
            }
        }

        mountAssistantWidget('hitl', contentId);
    } catch (e) {
        console.error("Error opening HITL inspector:", e);
    }
}

function switchHitlTab(tabName) {
    ['script', 'scenes', 'telemetry', 'assistant'].forEach(t => {
        const tabEl = document.getElementById(`hitlTab${t.charAt(0).toUpperCase() + t.slice(1)}`);
        const btnEl = document.getElementById(`hitlTab${t.charAt(0).toUpperCase() + t.slice(1)}Btn`);
        if (tabEl) tabEl.style.display = (t === tabName) ? 'block' : 'none';
        if (btnEl) btnEl.classList.toggle('active', t === tabName);
    });
}

async function hitlApprove() {
    if (!currentHitlContentId) return;
    try {
        const res = await fetch(`${API_BASE}/content/${currentHitlContentId}/approve`, { method: 'POST' });
        if (res.ok) {
            alert("Content approved for publishing!");
            toggleModal('hitlModal');
            fetchPipeline();
        }
    } catch (e) {
        console.error("Failed to approve content:", e);
    }
}

async function hitlResume() {
    if (!currentHitlContentId) return;
    try {
        await resumePipelineWorker(currentHitlContentId);
        toggleModal('hitlModal');
    } catch (e) {
        console.error("Failed to resume content:", e);
    }
}

async function applyHitlAudioMix() {
    if (!currentHitlContentId) return;
    const btn = document.getElementById('hitlApplyAudioBtn');
    const statusEl = document.getElementById('hitlAudioStatus');
    const enableVoice = Boolean(document.getElementById('hitlEnableVoice')?.checked);
    const enableMusic = Boolean(document.getElementById('hitlEnableMusic')?.checked);
    const enableSfx = Boolean(document.getElementById('hitlEnableSfx')?.checked);
    const enableText = Boolean(document.getElementById('hitlEnableText')?.checked);
    const musicChoice = _parseMusicChoice(document.getElementById('hitlMusicStyle')?.value || 'auto');
    const voiceName = document.getElementById('hitlVoiceName')?.value || null;

    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="ri-loader-4-line spin"></i> Applying mix...';
    }
    if (statusEl) {
        statusEl.style.display = 'block';
        statusEl.style.color = '#a29bfe';
        statusEl.innerText = 'Synthesizing & mixing selected layers...';
    }

    try {
        const res = await fetch(`${API_BASE}/content/${currentHitlContentId}/audio-mix`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                enable_voice: enableVoice,
                enable_music: enableMusic,
                enable_sfx: enableSfx,
                enable_text: enableText,
                music_style: musicChoice.music_style,
                music_track: musicChoice.music_track,
                voice_name: voiceName,
            }),
        });
        if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            throw new Error(err.detail || `HTTP ${res.status}`);
        }
        const data = await res.json();
        const player = document.getElementById('hitlVideoPlayer');
        if (player && data.video_path) {
            player.src = getAssetUrl(data.video_path) + '?t=' + Date.now();
            player.load();
            player.play().catch(() => {});
        }
        if (statusEl) {
            const parts = [];
            if (data.enable_voice) parts.push('Narration');
            if (data.enable_music) parts.push(`Music (${data.music_track || data.music_style})`);
            if (data.enable_sfx) parts.push('Realistic SFX');
            if (data.enable_text && !data.text_removal_requires_regen) parts.push('On-Screen Text');
            if (data.text_removal_requires_regen) {
                statusEl.style.color = '#fdcb6e';
                statusEl.innerText = `${parts.length ? 'Applied: ' + parts.join(' + ') + '. ' : ''}Text preference set to OFF — click "Regenerate Visuals" below to remove previously burned captions.`;
            } else {
                statusEl.style.color = '#00b894';
                statusEl.innerText = parts.length ? `Applied: ${parts.join(' + ')}` : 'Audio muted cleanly (no text).';
            }
        }
        if (typeof loadVideosView === 'function') loadVideosView();
        if (typeof fetchPipeline === 'function') fetchPipeline();
    } catch (e) {
        if (statusEl) {
            statusEl.style.color = '#ff7675';
            statusEl.innerText = `Mix failed: ${e.message}`;
        }
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = '<i class="ri-equalizer-line"></i> Apply Audio Mix (No Re-render)';
        }
    }
}

async function hitlDelete() {
    if (!currentHitlContentId) return;
    const titleEl = document.getElementById('hitlTitle');
    const title = titleEl ? titleEl.innerText.trim() : '';
    const deleted = await deleteContent(currentHitlContentId, title);
    if (deleted) {
        const player = document.getElementById('hitlVideoPlayer');
        if (player) {
            player.pause();
            player.removeAttribute('src');
            player.load();
        }
        currentHitlContentId = null;
        toggleModal('hitlModal');
    }
}

async function hitlRegenerate(mode = 'full') {
    if (!currentHitlContentId) return;

    const labels = {
        visuals: {
            confirm: 'Regenerate visuals only?\n\nYour script and scene plan will be kept.\nOnly images, audio, and video will be re-generated.\n\nThis is ~4× faster than a full regeneration.',
            toast: 'Regenerating visuals — script preserved. Images, audio & video will be re-generated.',
        },
        full: {
            confirm: 'Start a full regeneration?\n\nEverything will be re-generated from scratch:\nresearch, script, scenes, images, audio, and video.\n\nThis will take the full pipeline time.',
            toast: 'Full regeneration triggered. All stages will re-run from scratch.',
        },
    };

    const label = labels[mode] || labels.full;
    if (!confirm(label.confirm)) return;

    // Disable both regen buttons while the request is in flight
    const visBtnEl = document.getElementById('hitlRegenVisualsBtn');
    const fullBtnEl = document.getElementById('hitlRegenBtn');
    if (visBtnEl) visBtnEl.disabled = true;
    if (fullBtnEl) fullBtnEl.disabled = true;

    try {
        const res = await fetch(`${API_BASE}/content/${currentHitlContentId}/regenerate`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ mode }),
        });

        if (res.ok) {
            const data = await res.json();
            alert(label.toast);
            toggleModal('hitlModal');
            fetchPipeline();
        } else {
            const err = await res.json().catch(() => ({}));
            alert(`Regeneration failed: ${err.detail || res.statusText}`);
        }
    } catch (e) {
        console.error('Failed to regenerate content:', e);
        alert('Network error — could not trigger regeneration.');
    } finally {
        if (visBtnEl) visBtnEl.disabled = false;
        if (fullBtnEl) fullBtnEl.disabled = false;
    }
}

// Initialize terminal handlers
if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', setupDraggableTerminal);
} else {
    setupDraggableTerminal();
}

// ============================================================
// PIPELINE INSPECTOR
// ============================================================

let _inspectorContentId = null;
let _inspectorPollTimer = null;

async function loadInspectorView() {
    // Populate the left content list using the same endpoint as the dashboard
    try {
        const res = await fetch(`${API_BASE}/content/`);
        const items = res.ok ? await res.json() : [];
        const listEl = document.getElementById('inspector-list');
        if (!listEl) return;

        if (!items.length) {
            listEl.innerHTML = '<div style="color: var(--text-muted); font-size: 13px; padding: 8px 0;">No content yet. Create an idea to get started.</div>';
            return;
        }

        listEl.innerHTML = items.map(c => {
            const statusColor = {
                awaiting_approval: '#fdcb6e',
                failed: '#ff7675',
                approved: '#00b894',
                published: '#00cec9',
            }[c.status] || '#a29bfe';
            const isActive = c.id === _inspectorContentId;
            return `
                <div onclick="inspectContent('${c.id}')"
                     style="padding: 10px 12px; border-radius: 10px; cursor: pointer;
                            background: ${isActive ? 'rgba(108,92,231,0.2)' : 'rgba(255,255,255,0.04)'};
                            border: 1px solid ${isActive ? 'rgba(162,155,254,0.5)' : 'rgba(255,255,255,0.06)'};
                            transition: all 0.15s;">
                    <div style="font-size: 13px; font-weight: 600; color: #fff; margin-bottom: 4px; line-height: 1.3;">
                        ${escapeHtml(c.title || 'Untitled')}
                    </div>
                    <div style="font-size: 11px; color: ${statusColor};">
                        ● ${c.status || 'unknown'}
                    </div>
                </div>`;
        }).join('');
    } catch (e) {
        console.error('Inspector list error:', e);
    }
}

async function inspectContent(contentId) {
    _inspectorContentId = contentId;

    // Highlight selected item in list
    loadInspectorView();

    // Clear auto-refresh
    if (_inspectorPollTimer) clearInterval(_inspectorPollTimer);

    await _renderInspector(contentId);

    // Auto-refresh if pipeline is still running
    _inspectorPollTimer = setInterval(async () => {
        const detailEl = document.getElementById('inspector-detail');
        if (!detailEl || _inspectorContentId !== contentId) {
            clearInterval(_inspectorPollTimer);
            return;
        }
        await _renderInspector(contentId, true);
    }, 3500);
}

async function _renderInspector(contentId, isRefresh = false) {
    const detailEl = document.getElementById('inspector-detail');
    if (!detailEl) return;

    if (!isRefresh) {
        detailEl.innerHTML = `<div class="glass" style="border-radius:16px;padding:24px;text-align:center;color:var(--text-muted);">
            <i class="ri-loader-4-line spin" style="font-size:28px;display:block;margin-bottom:8px;"></i>Loading...</div>`;
    }

    try {
        const res = await fetch(`${API_BASE}/content/${contentId}/inspect`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const d = await res.json();

        // Stop polling if pipeline is done or idle
        const running = d.pipeline_run_status === 'running' || (d.active_job && d.active_job.status === 'running');
        if (!running && isRefresh) {
            clearInterval(_inspectorPollTimer);
        }

        detailEl.innerHTML = _buildInspectorHTML(d, contentId);
        mountAssistantWidget('inspector', contentId, isRefresh);
    } catch (e) {
        console.error('Inspector render error:', e);
        if (!isRefresh) {
            detailEl.innerHTML = `<div class="glass" style="border-radius:16px;padding:24px;color:#ff7675;">
                Failed to load inspector data: ${e.message}</div>`;
        }
    }
}

function _buildInspectorHTML(d, contentId) {
    const st = d.stages;
    const job = d.active_job;
    const currentStage = d.pipeline_run_stage || '';
    const isRunning = d.pipeline_run_status === 'running' || (job && ['queued', 'dispatching', 'running', 'resuming'].includes(job.status));
    const isFailed = !isRunning && (d.pipeline_run_status === 'failed' || d.status === 'failed');
    const isCancelled = !isRunning && (d.pipeline_run_status === 'cancelled' || d.status === 'cancelled');

    const stageIcon = s => ({
        done: '<i class="ri-checkbox-circle-fill" style="color:#00b894;"></i>',
        running: '<i class="ri-loader-4-line spin" style="color:#a29bfe;"></i>',
        failed: '<i class="ri-close-circle-fill" style="color:#ff7675;"></i>',
        pending: '<i class="ri-time-line" style="opacity:0.35;"></i>',
    }[s]);

    function stageStatus(done, stageTag) {
        if (done) return 'done';
        const tags = { research:'RESEARCH', strategy:'STRATEGY', script:'SCRIPT', scenes:'SCENES', media:'GENERATING_ASSETS', render:'RENDER' };
        const statuses = { research:'researching', strategy:'strategizing', script:'scripting', scenes:'planning_scenes', media:'generating_assets', render:'rendering_video' };
        const liveStage = ((job && job.current_stage && job.current_stage !== 'NEW') ? job.current_stage : '') || currentStage || '';
        if (isRunning && (liveStage.includes(tags[stageTag] || stageTag.toUpperCase()) || (stageTag === 'media' && liveStage.includes('ASSETS')) || d.status === statuses[stageTag])) return 'running';
        if (isFailed && !done) return 'failed';
        return 'pending';
    }

    function rerunBtn(stage, label) {
        return `<button onclick="rerunFromStage('${contentId}','${stage}')"
                style="padding:5px 12px;font-size:11px;border-radius:8px;border:1px solid rgba(255,255,255,0.15);
                       background:rgba(255,255,255,0.06);color:#fff;cursor:pointer;display:flex;align-items:center;gap:5px;">
                <i class="ri-refresh-line"></i> ${label}</button>`;
    }

    function stageCard(icon, title, stageKey, done, body) {
        const s = stageStatus(done, stageKey);
        const borderColor = { done:'rgba(0,184,148,0.3)', running:'rgba(162,155,254,0.5)', failed:'rgba(255,118,117,0.4)', pending:'rgba(255,255,255,0.06)' }[s];
        return `
        <div class="glass" style="border-radius:14px;padding:18px;border:1px solid ${borderColor};">
            <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:${done ? '14px' : '0'};">
                <div style="display:flex;align-items:center;gap:10px;">
                    <span style="font-size:18px;">${icon}</span>
                    <span style="font-weight:700;font-size:14px;">${title}</span>
                    <span style="font-size:18px;">${stageIcon(s)}</span>
                </div>
                <div style="display:flex;gap:8px;">
                    ${done || s==='failed' ? rerunBtn(stageKey, 'Re-run') : ''}
                </div>
            </div>
            ${done ? body : (s === 'running' ? '<div style="font-size:12px;color:#a29bfe;margin-top:10px;"><i class="ri-loader-4-line spin"></i> Running now...</div>' : '')}
        </div>`;
    }

    function pill(label, value) {
        if (!value) return '';
        return `<span style="display:inline-block;padding:3px 9px;background:rgba(255,255,255,0.07);border-radius:100px;font-size:11px;color:var(--text-muted);margin:2px;">${label}: <strong style="color:#fff;">${escapeHtml(String(value))}</strong></span>`;
    }

    function jsonList(arr) {
        if (!arr || !arr.length) return '';
        return `<ul style="margin:8px 0 0 0;padding-left:18px;font-size:12px;color:var(--text-muted);">
            ${arr.slice(0,6).map(x => `<li style="margin-bottom:3px;">${escapeHtml(String(x))}</li>`).join('')}
            ${arr.length > 6 ? `<li style="opacity:0.5;">+${arr.length-6} more</li>` : ''}
        </ul>`;
    }

    // --- Research ---
    const researchBody = `
        ${st.research.summary ? `<p style="font-size:13px;color:var(--text-muted);margin-bottom:10px;">${escapeHtml(st.research.summary)}</p>` : ''}
        ${jsonList(st.research.key_points)}
        ${st.research.hooks && st.research.hooks.length ? `
            <div style="margin-top:10px;font-size:11px;font-weight:700;color:#a29bfe;text-transform:uppercase;letter-spacing:0.06em;">Hook Angles</div>
            ${jsonList(st.research.hooks)}` : ''}`;

    // --- Strategy ---
    const strategyBody = `
        ${st.strategy.content_angle ? `<div style="font-size:13px;margin-bottom:6px;"><strong>Angle:</strong> ${escapeHtml(st.strategy.content_angle)}</div>` : ''}
        ${st.strategy.target_audience ? `<div style="font-size:12px;color:var(--text-muted);margin-bottom:6px;"><strong>Audience:</strong> ${escapeHtml(st.strategy.target_audience)}</div>` : ''}
        ${st.strategy.hook_strategy ? `<div style="font-size:12px;color:var(--text-muted);"><strong>Hook Strategy:</strong> ${escapeHtml(st.strategy.hook_strategy)}</div>` : ''}`;

    // --- Script ---
    const scriptBody = `
        <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px;">
            ${pill('v', st.script.version)} ${pill('~', (st.script.estimated_duration || '') + 's')} ${pill('words', st.script.word_count)}
        </div>
        <div style="background:rgba(0,0,0,0.3);border-radius:10px;padding:12px;font-size:12px;line-height:1.6;">
            <div style="color:#fdcb6e;font-size:10px;font-weight:700;text-transform:uppercase;margin-bottom:4px;">Hook</div>
            <div style="color:#fff;margin-bottom:10px;">${escapeHtml(st.script.hook || '')}</div>
            <div style="color:#a29bfe;font-size:10px;font-weight:700;text-transform:uppercase;margin-bottom:4px;">Body</div>
            <div style="color:var(--text-muted);margin-bottom:10px;white-space:pre-wrap;">${escapeHtml(st.script.body || '')}</div>
            <div style="color:#00b894;font-size:10px;font-weight:700;text-transform:uppercase;margin-bottom:4px;">CTA</div>
            <div style="color:#fff;">${escapeHtml(st.script.cta || '')}</div>
        </div>`;

    // --- Scenes ---
    const scenesBody = st.scenes.items.map(sc => {
        const imgAsset = sc.image_asset;
        const imgHtml = imgAsset
            ? `<div style="width:72px;height:72px;flex-shrink:0;border-radius:8px;overflow:hidden;background:#000;">
                   <img src="${getAssetUrl(imgAsset.path)}" style="width:100%;height:100%;object-fit:cover;" onerror="this.style.display='none'">
               </div>`
            : `<div style="width:72px;height:72px;flex-shrink:0;border-radius:8px;background:rgba(255,255,255,0.05);display:flex;align-items:center;justify-content:center;color:var(--text-muted);">
                   <i class="ri-image-line"></i>
               </div>`;
        const audioHtml = sc.audio_asset
            ? `<audio controls style="width:100%;height:28px;margin-top:6px;" src="${getAssetUrl(sc.audio_asset.path)}"></audio>`
            : '';
        return `
            <div style="display:flex;gap:12px;padding:10px;background:rgba(0,0,0,0.25);border-radius:10px;border:1px solid rgba(255,255,255,0.05);">
                ${imgHtml}
                <div style="flex:1;min-width:0;">
                    <div style="font-size:11px;font-weight:700;color:#a29bfe;margin-bottom:4px;">Scene ${sc.scene_number} · ${sc.duration || '?'}s · ${sc.transition || 'fade'}</div>
                    <div style="font-size:12px;color:#fff;margin-bottom:4px;">${escapeHtml(sc.narration || '')}</div>
                    <div style="font-size:11px;color:var(--text-muted);">🎨 ${escapeHtml(sc.visual_prompt || sc.visual_description || '')}</div>
                    ${audioHtml}
                </div>
            </div>`;
    }).join('');

    // --- Final video ---
    const fv = st.render.final_video;
    const renderBody = fv
        ? `<video controls style="width:100%;max-height:300px;border-radius:10px;background:#000;"
               src="${getAssetUrl(fv.path)}?t=${Date.now()}"></video>`
        : '';

    // --- Status bar ---
    let statusBar = '';
    if (isRunning) {
        const badge = getStageBadge(d.status);
        const stageText = ((job && job.current_stage && job.current_stage !== 'NEW') ? job.current_stage : '') || (currentStage && currentStage !== 'INIT' ? currentStage : '') || badge.label;
        const pct = (job && typeof job.progress_percent === 'number' && job.progress_percent > 0)
            ? job.progress_percent
            : (badge.percent || 5);
        statusBar = `
        <div class="glass" style="border-radius:12px;padding:12px 16px;border:1px solid rgba(162,155,254,0.3);">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;">
                <div style="display:flex;align-items:center;gap:12px;">
                    <i class="ri-loader-4-line spin" style="color:#a29bfe;font-size:18px;"></i>
                    <div>
                        <div style="font-size:13px;font-weight:700;color:#a29bfe;">${escapeHtml(stageText)}</div>
                        <div style="font-size:11px;color:var(--text-muted);">Progress: ${pct}% · Job: ${(job && job.job_id) || 'active'}</div>
                    </div>
                </div>
                <button onclick="killPipeline('${contentId}', '${escapeHtml(d.title || '')}')"
                    style="padding:7px 14px;font-size:12px;border-radius:8px;border:1px solid rgba(255,118,117,0.5);background:rgba(214,48,49,0.25);color:#ff7675;font-weight:700;cursor:pointer;display:flex;align-items:center;gap:6px;">
                    <i class="ri-stop-circle-fill"></i> Kill Pipeline
                </button>
            </div>
            <div style="width:100%;background:rgba(255,255,255,0.06);height:5px;border-radius:3px;margin-top:10px;overflow:hidden;">
                <div style="width:${pct}%;background:linear-gradient(90deg,#6c5ce7,#00b894);height:100%;transition:width 0.4s ease;"></div>
            </div>
        </div>`;
    } else if (isCancelled) {
        statusBar = `
        <div class="glass" style="border-radius:12px;padding:12px 16px;display:flex;align-items:center;justify-content:space-between;gap:12px;border:1px solid rgba(253,203,110,0.4);">
            <div>
                <div style="font-size:13px;font-weight:700;color:#fdcb6e;">🛑 Pipeline stopped</div>
                <div style="font-size:11px;color:var(--text-muted);margin-top:4px;">${escapeHtml(d.pipeline_run_error || 'Stopped by user')}</div>
            </div>
            <button onclick="resumePipelineWorker('${contentId}')"
                style="padding:7px 14px;font-size:12px;border-radius:8px;border:1px solid rgba(162,155,254,0.4);background:rgba(162,155,254,0.2);color:#a29bfe;font-weight:700;cursor:pointer;display:flex;align-items:center;gap:6px;">
                <i class="ri-play-circle-line"></i> Resume Pipeline
            </button>
        </div>`;
    } else if (isFailed) {
        statusBar = `
        <div class="glass" style="border-radius:12px;padding:12px 16px;display:flex;align-items:center;justify-content:space-between;gap:12px;border:1px solid rgba(255,118,117,0.4);">
            <div style="min-width:0;flex:1;">
                <div style="font-size:13px;font-weight:700;color:#ff7675;">⚠ Pipeline failed</div>
                <div style="font-size:11px;color:var(--text-muted);margin-top:4px;word-break:break-word;">${escapeHtml(d.pipeline_run_error || 'Unknown error')}</div>
            </div>
            <button onclick="resumePipelineWorker('${contentId}')"
                style="padding:7px 14px;font-size:12px;border-radius:8px;border:1px solid rgba(255,118,117,0.45);background:rgba(214,48,49,0.25);color:#ff7675;font-weight:700;cursor:pointer;display:flex;align-items:center;gap:6px;flex-shrink:0;">
                <i class="ri-refresh-line"></i> Retry / Resume
            </button>
        </div>`;
    }

    // --- Bottom action bar ---
    const actionBar = d.status === 'awaiting_approval' ? `
        <div class="glass" style="border-radius:14px;padding:16px;display:flex;gap:10px;flex-wrap:wrap;align-items:center;border:1px solid rgba(0,184,148,0.3);">
            <span style="font-size:13px;font-weight:600;color:#fff;flex:1;">Ready for review</span>
            <button onclick="openHitlInspector('${contentId}')" style="padding:8px 16px;background:linear-gradient(135deg,#00b894,#00cec9);border:none;border-radius:10px;color:#fff;font-weight:700;cursor:pointer;">
                <i class="ri-eye-line"></i> Review &amp; Approve
            </button>
            <button onclick="rerunFromStage('${contentId}','media')" style="padding:8px 14px;background:rgba(253,203,110,0.15);border:1px solid rgba(253,203,110,0.3);border-radius:10px;color:#fdcb6e;cursor:pointer;font-size:13px;">
                🖼️ Regen Visuals
            </button>
            <button onclick="rerunFromStage('${contentId}','research')" style="padding:8px 14px;background:rgba(255,118,117,0.1);border:1px solid rgba(255,118,117,0.3);border-radius:10px;color:#ff7675;cursor:pointer;font-size:13px;">
                🔄 Full Regen
            </button>
        </div>` : '';

    return [
        statusBar,
        `<div style="display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:4px;">
            <div style="display:flex;align-items:baseline;gap:10px;">
                <h2 style="font-size:18px;font-weight:800;color:#fff;margin:0;">${escapeHtml(d.title || 'Untitled')}</h2>
                <span style="font-size:12px;color:var(--text-muted);">${d.status || ''}</span>
                ${d.quality_score != null ? `<span style="font-size:12px;color:#fdcb6e;">⭐ ${d.quality_score}</span>` : ''}
            </div>
            <button onclick="deleteContent('${contentId}', '${escapeHtml(d.title || '')}')"
                style="padding:6px 14px;font-size:12px;border-radius:8px;border:1px solid rgba(255,118,117,0.3);background:rgba(255,118,117,0.1);color:#ff7675;cursor:pointer;display:flex;align-items:center;gap:6px;"
                title="Delete this content item and all generated assets">
                <i class="ri-delete-bin-line"></i> Delete
            </button>
        </div>`,
        stageCard('🔬', 'Research', 'research', st.research.done, researchBody),
        stageCard('🎯', 'Strategy', 'strategy', st.strategy.done, strategyBody),
        stageCard('📝', 'Script', 'script', st.script.done, scriptBody),
        stageCard(`🎬 Scenes (${st.scenes.count})`, '', 'scenes', st.scenes.done, scenesBody),
        stageCard('🖼️', `Media · ${st.media.image_count} images · ${st.media.audio_count} audio clips`, 'media', st.media.done, ''),
        stageCard('🎥', 'Final Video', 'render', st.render.done, renderBody),
        actionBar,
        `<div id="inspectorAssistantMount"></div>`,
    ].filter(Boolean).join('');
}

async function rerunFromStage(contentId, stage) {
    const stageLabels = {
        research: 'Research (and everything after)',
        strategy: 'Strategy (and everything after)',
        script:   'Script (and scenes + media)',
        scenes:   'Scene plan (and media)',
        media:    'Images, audio, and video only',
        render:   'Final video render only',
    };
    const label = stageLabels[stage] || stage;
    if (!confirm(`Re-run from: ${label}?\n\nAll downstream pipeline data will be cleared and re-generated.`)) return;

    try {
        const res = await fetch(`${API_BASE}/content/${contentId}/rerun-from/${stage}`, { method: 'POST' });
        if (res.ok) {
            await loadInspectorView();
            await inspectContent(contentId);
        } else {
            const err = await res.json().catch(() => ({}));
            alert(`Re-run failed: ${err.detail || res.statusText}`);
        }
    } catch (e) {
        alert(`Network error: ${e.message}`);
    }
}

// -------------------------------------------------------------
// EDITORIAL STUDIO CONTROLLER (Descript-style UX)
// -------------------------------------------------------------

let currentStudioContentId = null;
let currentStudioPlatform = 'youtube_shorts';

async function loadStudioView() {
    try {
        const res = await fetch(`${API_BASE}/content`);
        if (!res.ok) return;
        const contents = await res.json();
        
        const select = document.getElementById('studio-content-select');
        if (!select) return;
        select.innerHTML = '<option value="">Select project...</option>';

        contents.forEach(c => {
            const opt = document.createElement('option');
            opt.value = c.id;
            opt.textContent = `${c.title} (${c.status})`;
            select.appendChild(opt);
        });

        if (!currentStudioContentId && contents.length > 0) {
            currentStudioContentId = contents[0].id;
        }

        if (currentStudioContentId) {
            select.value = currentStudioContentId;
            await refreshStudioProject(currentStudioContentId);
        }
    } catch (e) {
        console.error('Failed to load studio view:', e);
    }
}

async function onStudioContentSelected(contentId) {
    currentStudioContentId = contentId;
    if (contentId) {
        await refreshStudioProject(contentId);
    }
}

async function refreshStudioProject(contentId) {
    try {
        const res = await fetch(`${API_BASE}/content/${contentId}/inspect`);
        if (!res.ok) return;
        const data = await res.json();

        renderStudioStepper(data);
        renderStudioScenes(data.scenes || []);
        updateStudioPlatformPreview(data);
    } catch (e) {
        console.error('Error refreshing studio project:', e);
    }
}

function renderStudioStepper(data) {
    const stepper = document.getElementById('studio-stage-stepper');
    if (!stepper) return;

    const st = data.stage_status || {};
    const stages = [
        { icon: '🔬', name: 'Research', done: st.research?.done },
        { icon: '🧠', name: 'Strategy', done: st.strategy?.done },
        { icon: '✍️', name: 'Script', done: st.script?.done },
        { icon: '🎨', name: 'Visuals', done: st.media?.image_count > 0 },
        { icon: '🎙', name: 'Voice', done: st.media?.audio_count > 0 },
        { icon: '🎬', name: 'Render', done: st.render?.done },
        { icon: '🧪', name: 'QA', done: data.status === 'awaiting_approval' || data.status === 'approved' },
    ];

    stepper.innerHTML = stages.map(s => `
        <div style="display: flex; flex-direction: column; align-items: center; gap: 6px; flex: 1;">
            <div style="width: 36px; height: 36px; border-radius: 50%; display: flex; align-items: center; justify-content: center; font-size: 16px; background: ${s.done ? 'rgba(0, 184, 148, 0.2)' : 'rgba(255,255,255,0.06)'}; border: 2px solid ${s.done ? '#00b894' : 'rgba(255,255,255,0.1)'}; color: ${s.done ? '#00b894' : 'var(--text-muted)'};">
                ${s.done ? '<i class="ri-check-line" style="font-weight: bold;"></i>' : s.icon}
            </div>
            <span style="font-size: 11px; font-weight: 600; color: ${s.done ? '#00b894' : 'var(--text-muted)'};">${s.name}</span>
        </div>
    `).join('');
}

function renderStudioScenes(scenes) {
    const list = document.getElementById('studio-scenes-list');
    if (!list) return;

    if (!scenes || scenes.length === 0) {
        list.innerHTML = '<div style="color: var(--text-muted); font-size: 13px; text-align: center; padding: 20px;">No scenes generated yet.</div>';
        return;
    }

    list.innerHTML = scenes.map(s => `
        <div class="glass" style="padding: 12px; border-radius: 10px; display: flex; gap: 14px; align-items: center;">
            <div style="width: 32px; height: 32px; border-radius: 8px; background: rgba(108, 92, 231, 0.2); color: #a29bfe; display: flex; align-items: center; justify-content: center; font-weight: bold; font-size: 13px;">
                #${s.scene_number}
            </div>
            <div style="flex-grow: 1;">
                <div style="font-weight: 600; font-size: 13px; color: white; margin-bottom: 2px;">
                    ${s.visual_prompt || s.visual_description || 'Visual Scene'}
                </div>
                <div style="color: var(--text-muted); font-size: 12px;">
                    "${s.narration || ''}" (${s.duration || 5}s)
                </div>
            </div>
            <span style="font-size: 11px; padding: 2px 8px; border-radius: 4px; background: rgba(0, 184, 148, 0.15); color: #00b894;">Ready</span>
        </div>
    `).join('');
}

function setStudioPlatform(platformKey, btnEl) {
    currentStudioPlatform = platformKey;
    document.querySelectorAll('.platform-btn').forEach(b => {
        b.style.background = 'transparent';
        b.style.color = 'var(--text-muted)';
    });
    if (btnEl) {
        btnEl.style.background = 'rgba(108, 92, 231, 0.2)';
        btnEl.style.color = 'white';
    }
    updateStudioPlatformDetails();
}

function updateStudioPlatformPreview(data) {
    updateStudioPlatformDetails(data?.content?.title);
}

function updateStudioPlatformDetails(topic) {
    const title = topic || 'Current Project';
    const hookEl = document.getElementById('studio-platform-hook');
    const captionEl = document.getElementById('studio-platform-caption');
    const ctaEl = document.getElementById('studio-platform-cta');
    if (!hookEl) return;

    if (currentStudioPlatform === 'linkedin') {
        hookEl.textContent = `Most enterprise teams building ${title} are failing at the operational layer.`;
        captionEl.textContent = `3 production lessons from scaling ${title} to millions of operations. Swipe through the carousel. ➡️`;
        ctaEl.textContent = 'What has been your team\'s experience? Comment below.';
    } else if (currentStudioPlatform === 'tiktok') {
        hookEl.textContent = `Stop scrolling if you are still using default prompt settings for ${title}.`;
        captionEl.textContent = `Have you encountered this bug yet? Let me know! #coding #ai #tech`;
        ctaEl.textContent = 'Drop your hottest take in the comments.';
    } else if (currentStudioPlatform === 'x_thread') {
        hookEl.textContent = `Everyone is talking about ${title}, but 95% of teams get stuck in demo land. 🧵👇`;
        captionEl.textContent = `A masterclass on production architecture in 6 tweets.`;
        ctaEl.textContent = 'Retweet the first tweet if you found this valuable!';
    } else {
        hookEl.textContent = `Why 90% of engineers misunderstand ${title} in production.`;
        captionEl.textContent = `The complete operational breakdown of ${title}. Subscribe for daily deep dives! #shorts`;
        ctaEl.textContent = 'Subscribe for daily production breakdowns.';
    }
}

async function studioTriggerAction(action) {
    if (!currentStudioContentId) {
        alert('Please select a project first.');
        return;
    }

    if (action === 'preview') {
        switchTab(null, 'pipeline');
        await inspectContent(currentStudioContentId);
    } else if (action === 'approve') {
        try {
            const res = await fetch(`${API_BASE}/content/${currentStudioContentId}/approve`, { method: 'POST' });
            if (res.ok) {
                alert('Content successfully approved!');
                await refreshStudioProject(currentStudioContentId);
            } else {
                const err = await res.json().catch(() => ({}));
                alert(`Approval error: ${err.detail || res.statusText}`);
            }
        } catch (e) {
            alert(`Network error: ${e.message}`);
        }
    }
}

// ============================================================
// INTERACTIVE AI QUALITY COACH & VIDEO IMPROVER
// ============================================================

const _assistantState = {
    hitl: { contentId: null, history: [], draft: '', autoApply: true, busy: false },
    inspector: { contentId: null, history: [], draft: '', autoApply: true, busy: false },
};

function _assistantMountId(scope) {
    return scope === 'hitl' ? 'hitlAssistantMount' : 'inspectorAssistantMount';
}

function mountAssistantWidget(scope, contentId, isRefresh = false) {
    const mount = document.getElementById(_assistantMountId(scope));
    if (!mount) return;
    const state = _assistantState[scope];

    if (isRefresh && state.contentId === contentId) {
        const inputEl = document.getElementById(`${scope}AssistantInput`);
        if (inputEl) state.draft = inputEl.value;
    }

    const sameContent = state.contentId === contentId;
    state.contentId = contentId;

    mount.innerHTML = `
        <div class="glass" style="border-radius:14px;padding:14px;border:1px solid rgba(0,206,201,0.3);background:rgba(12,15,24,0.75);">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:10px;">
                <div style="display:flex;align-items:center;gap:8px;">
                    <i class="ri-sparkling-2-fill" style="color:#00cec9;font-size:16px;"></i>
                    <span style="font-size:13px;font-weight:700;color:#fff;">Interactive AI Quality Coach</span>
                </div>
                <button type="button" onclick="clearAssistantChat('${scope}')"
                    style="padding:3px 9px;font-size:11px;border-radius:6px;border:1px solid rgba(255,255,255,0.12);background:transparent;color:var(--text-muted);cursor:pointer;">
                    Clear
                </button>
            </div>
            <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px;">
                <button type="button" onclick="quickAskAssistant('${scope}', 'Analyze this video quality score, script, and scenes — what could be improved?')"
                    style="padding:4px 9px;font-size:11px;border-radius:999px;border:1px solid rgba(162,155,254,0.3);background:rgba(162,155,254,0.1);color:#a29bfe;cursor:pointer;">
                    Diagnose Quality
                </button>
                <button type="button" onclick="quickAskAssistant('${scope}', 'Improve Scene 1 visual prompt to be sharper and more dramatic, then re-render Scene 1.')"
                    style="padding:4px 9px;font-size:11px;border-radius:999px;border:1px solid rgba(0,184,148,0.3);background:rgba(0,184,148,0.1);color:#00b894;cursor:pointer;">
                    Upgrade Scene 1 &amp; Re-render
                </button>
                <button type="button" onclick="quickAskAssistant('${scope}', 'Make the hook punchier and save a pacing rule for all future videos.')"
                    style="padding:4px 9px;font-size:11px;border-radius:999px;border:1px solid rgba(253,203,110,0.3);background:rgba(253,203,110,0.1);color:#fdcb6e;cursor:pointer;">
                    Tighten Hook + Remember
                </button>
            </div>
            <div id="${scope}AssistantMessages"
                style="display:flex;flex-direction:column;gap:8px;max-height:240px;overflow-y:auto;padding:10px;border-radius:10px;background:rgba(0,0,0,0.35);margin-bottom:10px;font-size:12px;line-height:1.5;">
                <div style="color:var(--text-muted);">Loading AI Quality Coach...</div>
            </div>
            <div style="display:flex;align-items:center;gap:8px;margin-bottom:8px;">
                <input type="checkbox" id="${scope}AssistantAutoApply" ${state.autoApply ? 'checked' : ''}
                    onchange="_assistantState['${scope}'].autoApply = this.checked"
                    style="width:14px;height:14px;accent-color:#00cec9;cursor:pointer;">
                <label for="${scope}AssistantAutoApply" style="font-size:11px;color:var(--text-muted);cursor:pointer;margin:0;">
                    Auto-apply AI fixes &amp; trigger scene regeneration when requested
                </label>
            </div>
            <div style="display:flex;gap:8px;">
                <input type="text" id="${scope}AssistantInput" value="${escapeHtml(state.draft || '')}"
                    placeholder="Ask about quality, flaws, pacing, or say 'Fix scene 2...' "
                    oninput="_assistantState['${scope}'].draft = this.value"
                    onkeydown="if(event.key==='Enter'){event.preventDefault();sendAssistantMessage('${scope}');}"
                    style="flex:1;padding:9px 12px;border-radius:10px;border:1px solid rgba(255,255,255,0.15);background:rgba(255,255,255,0.05);color:#fff;font-size:12px;">
                <button type="button" id="${scope}AssistantSendBtn" onclick="sendAssistantMessage('${scope}')"
                    style="padding:9px 16px;border-radius:10px;border:none;background:linear-gradient(135deg,#00b894,#00cec9);color:#fff;font-weight:700;font-size:12px;cursor:pointer;white-space:nowrap;">
                    <i class="ri-send-plane-fill"></i> Ask / Fix
                </button>
            </div>
        </div>
    `;

    if (isRefresh && sameContent && state.history.length > 0) {
        _renderAssistantMessages(scope);
    } else {
        loadAssistantHistory(contentId, scope);
    }
}

async function loadAssistantHistory(contentId, scope) {
    const state = _assistantState[scope];
    try {
        const res = await fetch(`${API_BASE}/content/${contentId}/assistant/history`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        if (state.contentId !== contentId) return;
        state.history = Array.isArray(data.history) ? data.history : [];
        _renderAssistantMessages(scope);
    } catch (e) {
        const box = document.getElementById(`${scope}AssistantMessages`);
        if (box) box.innerHTML = `<div style="color:#ff7675;">Could not load assistant history: ${escapeHtml(e.message)}</div>`;
    }
}

function _renderAssistantMessages(scope) {
    const state = _assistantState[scope];
    const box = document.getElementById(`${scope}AssistantMessages`);
    if (!box) return;

    if (!state.history || state.history.length === 0) {
        box.innerHTML = `<div style="color:var(--text-muted);font-style:italic;">Ask anything about this video's script, visuals, audio, captions, or quality score — or tell me what to fix and re-render.</div>`;
        return;
    }

    box.innerHTML = state.history.map((m, idx) => {
        const isUser = m.role === 'user';
        const actions = Array.isArray(m.actions_applied) && m.actions_applied.length
            ? `<div style="margin-top:6px;display:flex;flex-wrap:wrap;gap:4px;">
                ${m.actions_applied.map(a => `<span style="padding:2px 8px;border-radius:999px;background:rgba(0,184,148,0.18);border:1px solid rgba(0,184,148,0.35);color:#00b894;font-size:10px;">✓ ${escapeHtml(a)}</span>`).join('')}
               </div>`
            : '';
        const pendingBtn = (!isUser && m.plan && (!m.actions_applied || m.actions_applied.length === 0))
            ? `<div style="margin-top:8px;">
                <button type="button" onclick="applyPendingAssistantFix('${scope}', ${idx})"
                    style="padding:5px 10px;border-radius:8px;border:1px solid rgba(0,206,201,0.4);background:rgba(0,206,201,0.18);color:#00cec9;font-size:11px;font-weight:700;cursor:pointer;">
                    <i class="ri-magic-line"></i> Apply Suggested Fix &amp; Regenerate
                </button>
               </div>`
            : '';
        return `
            <div style="align-self:${isUser ? 'flex-end' : 'flex-start'};max-width:92%;padding:8px 11px;border-radius:10px;
                background:${isUser ? 'rgba(108,92,231,0.28)' : 'rgba(255,255,255,0.06)'};
                border:1px solid ${isUser ? 'rgba(162,155,254,0.35)' : 'rgba(255,255,255,0.08)'};color:#fff;">
                <div style="font-size:10px;font-weight:700;color:${isUser ? '#a29bfe' : '#00cec9'};margin-bottom:2px;">
                    ${isUser ? 'YOU' : 'AI QUALITY COACH'}
                </div>
                <div style="white-space:pre-wrap;">${escapeHtml(m.content || '')}</div>
                ${actions}
                ${pendingBtn}
            </div>
        `;
    }).join('');
    box.scrollTop = box.scrollHeight;
}

function quickAskAssistant(scope, promptText) {
    const input = document.getElementById(`${scope}AssistantInput`);
    if (input) input.value = promptText;
    _assistantState[scope].draft = promptText;
    sendAssistantMessage(scope);
}

async function sendAssistantMessage(scope) {
    const state = _assistantState[scope];
    if (!state.contentId || state.busy) return;
    const input = document.getElementById(`${scope}AssistantInput`);
    const sendBtn = document.getElementById(`${scope}AssistantSendBtn`);
    const message = (input ? input.value : state.draft || '').trim();
    if (!message) return;

    state.busy = true;
    if (input) input.disabled = true;
    if (sendBtn) {
        sendBtn.disabled = true;
        sendBtn.innerHTML = `<i class="ri-loader-4-line spin"></i> Thinking...`;
    }

    state.history.push({ role: 'user', content: message });
    state.history.push({ role: 'assistant', content: 'Inspecting project script, scenes, quality metrics...' });
    _renderAssistantMessages(scope);

    try {
        const res = await fetch(`${API_BASE}/content/${state.contentId}/assistant/chat`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ message, auto_apply: !!state.autoApply }),
        });
        if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            throw new Error(err.detail || `HTTP ${res.status}`);
        }
        const data = await res.json();
        state.history = Array.isArray(data.history) ? data.history : [];
        state.draft = '';
        if (input) input.value = '';
        _renderAssistantMessages(scope);

        if (data.regeneration) {
            fetchPipeline();
            if (scope === 'inspector') {
                inspectContent(state.contentId);
            }
        }
    } catch (e) {
        state.history.pop();
        state.history.push({ role: 'assistant', content: `Error: ${e.message}` });
        _renderAssistantMessages(scope);
    } finally {
        state.busy = false;
        if (input) input.disabled = false;
        if (sendBtn) {
            sendBtn.disabled = false;
            sendBtn.innerHTML = `<i class="ri-send-plane-fill"></i> Ask / Fix`;
        }
    }
}

async function applyPendingAssistantFix(scope, historyIdx) {
    const state = _assistantState[scope];
    const item = state.history && state.history[historyIdx];
    if (!state.contentId || !item || !item.plan) return;
    try {
        const res = await fetch(`${API_BASE}/content/${state.contentId}/assistant/apply`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ plan: item.plan, trigger_regeneration: true }),
        });
        if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            throw new Error(err.detail || `HTTP ${res.status}`);
        }
        const data = await res.json();
        item.actions_applied = data.actions_applied || ['Applied fixes'];
        item.plan = null;
        _renderAssistantMessages(scope);
        fetchPipeline();
        if (scope === 'inspector') inspectContent(state.contentId);
    } catch (e) {
        alert(`Failed to apply AI fix: ${e.message}`);
    }
}

async function clearAssistantChat(scope) {
    const state = _assistantState[scope];
    if (!state.contentId) return;
    try {
        await fetch(`${API_BASE}/content/${state.contentId}/assistant/history`, { method: 'DELETE' });
        state.history = [];
        _renderAssistantMessages(scope);
    } catch (e) {
        console.error('Failed to clear assistant history:', e);
    }
}

// ── Optional Drama Series Studio ───────────────────────────────────────────
let _seriesCache = [];
let _activeSeriesId = null;
let _activeSeasonNum = 1;
let _activeEpisodeNum = 1;
let _activeDramaStage = 1;

function selectDramaStage(stageNum) {
    _activeDramaStage = stageNum;
    _renderSeriesWorkspace();
}

async function loadSeriesView() {
    const listEl = document.getElementById('seriesList');
    if (listEl) listEl.innerHTML = '<div style="font-size:12px;color:var(--text-muted);">Loading series...</div>';
    try {
        const res = await fetch(`${API_BASE}/series/`);
        _seriesCache = await res.json();
        if (!_activeSeriesId && _seriesCache.length > 0) _activeSeriesId = _seriesCache[0].id;
        _renderSeriesList();
        _renderSeriesWorkspace();
    } catch (err) {
        if (listEl) listEl.innerHTML = `<div style="color:#ff7675;font-size:12px;">Failed to load: ${err.message}</div>`;
    }
}

async function createDramaSeries(e) {
    e.preventDefault();
    const btn = e.target.querySelector('button[type="submit"]');
    const orig = btn ? btn.innerHTML : '';
    if (btn) { btn.disabled = true; btn.innerHTML = '<i class="ri-loader-4-line spin"></i> Generating Story Bible...'; }
    try {
        const payload = {
            premise: document.getElementById('seriesPremise').value.trim(),
            style_theme: document.getElementById('seriesStyle').value.trim() || 'K-pop / Modern K-Drama',
            episode_count: parseInt(document.getElementById('seriesEpCount').value || '4', 10),
            episode_duration: parseInt(document.getElementById('seriesEpDuration').value || '45', 10),
            cooldown_seconds: parseInt(document.getElementById('seriesCooldown').value || '30', 10),
            enable_tts: Boolean(document.getElementById('seriesEnableTts')?.checked ?? true),
            enable_subtitles: Boolean(document.getElementById('seriesEnableSubtitles')?.checked ?? true),
            enable_music: Boolean(document.getElementById('seriesEnableMusic')?.checked ?? true),
            comfyui_path: (document.getElementById('seriesComfyuiPath')?.value || '').trim() || null,
        };
        const res = await fetch(`${API_BASE}/series/`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
        _activeSeriesId = data.id;
        _activeEpisodeNum = 1;
        await loadSeriesView();
    } catch (err) {
        alert('Failed to create Drama Series: ' + err.message);
    } finally {
        if (btn) { btn.disabled = false; btn.innerHTML = orig; }
    }
}

function _renderSeriesList() {
    const listEl = document.getElementById('seriesList');
    if (!listEl) return;
    if (!_seriesCache.length) {
        listEl.innerHTML = '<p style="font-size:12px;color:var(--text-muted);">No drama series yet.</p>';
        return;
    }
    listEl.innerHTML = _seriesCache.map(s => `
        <div onclick="selectDramaSeries('${s.id}')" style="padding:10px;border-radius:10px;cursor:pointer;border:1px solid ${s.id === _activeSeriesId ? 'rgba(0,206,201,0.55)' : 'rgba(255,255,255,0.07)'};background:${s.id === _activeSeriesId ? 'rgba(0,206,201,0.1)' : 'rgba(255,255,255,0.03)'};">
            <div style="font-size:13px;font-weight:700;color:#fff;">${escapeHtml(s.title)}</div>
            <div style="font-size:11px;color:var(--text-muted);margin-top:2px;">${escapeHtml(s.style_theme)} · ${s.episode_count} eps (${s.episode_duration}s)</div>
            <div style="display:flex;justify-content:space-between;align-items:center;margin-top:6px;">
                <span style="font-size:10px;padding:2px 7px;border-radius:99px;background:rgba(162,155,254,0.18);color:#a29bfe;">${escapeHtml(s.status)}</span>
                <button type="button" onclick="event.stopPropagation();deleteDramaSeries('${s.id}')" style="border:none;background:transparent;color:#ff7675;cursor:pointer;font-size:12px;"><i class="ri-delete-bin-line"></i></button>
            </div>
        </div>
    `).join('');
}

function selectDramaSeries(id) {
    _activeSeriesId = id;
    _activeSeasonNum = 1;
    _activeEpisodeNum = 1;
    _renderSeriesList();
    _renderSeriesWorkspace();
}

function selectDramaSeason(seasonNum) {
    _activeSeasonNum = seasonNum;
    _activeEpisodeNum = 1;
    _renderSeriesWorkspace();
}

function selectDramaEpisode(epNum) {
    _activeEpisodeNum = epNum;
    _renderSeriesWorkspace();
}

async function deleteDramaSeries(id) {
    if (!confirm('Delete this Drama Series and all its episodes?')) return;
    await fetch(`${API_BASE}/series/${id}`, { method: 'DELETE' });
    if (_activeSeriesId === id) _activeSeriesId = null;
    await loadSeriesView();
}

async function deleteAllDramaSeries() {
    if (!confirm('Delete ALL Drama Series, episodes, character/location/prop sheets, and rendered videos? This cannot be undone.')) return;
    try {
        const res = await fetch(`${API_BASE}/series/`, { method: 'DELETE' });
        if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            throw new Error(err.detail || `HTTP ${res.status}`);
        }
        _activeSeriesId = null;
        await loadSeriesView();
    } catch (err) {
        alert('Failed to delete all Drama Series: ' + err.message);
    }
}

function _renderSeriesWorkspace() {
    const ws = document.getElementById('seriesWorkspace');
    if (!ws) return;
    const s = _seriesCache.find(x => x.id === _activeSeriesId);
    if (!s) {
        ws.innerHTML = '<p style="color:var(--text-muted);font-size:13px;">Select or create a Drama Series.</p>';
        return;
    }
    const bible = s.story_bible || {};
    const chars = bible.characters || [];
    const outlines = bible.episodes_outline || [];
    const eps = s.episodes || [];
    const seasonNums = [...new Set(eps.map(e => e.season_number || 1))].sort((a, b) => a - b);
    if (!seasonNums.includes(_activeSeasonNum)) _activeSeasonNum = seasonNums[0] || 1;
    const seasonEps = eps.filter(e => (e.season_number || 1) === _activeSeasonNum);
    const ep = seasonEps.find(e => e.episode_number === _activeEpisodeNum) || seasonEps[0];

    const bibleApproved = s.status !== 'bible_review';
    const allCharsApproved = chars.length > 0 && chars.every(c => Boolean(c.approved));
    const epScenes = (ep?.script_json || {}).scenes || [];
    const epLocs = ep?.locations_json || [];
    const epProps = ep?.props_json || [];
    const epSheetsReady = (epLocs.length + epProps.length) > 0 && epLocs.every(l => l.approved) && epProps.every(p => p.approved);
    const epClipsDone = epScenes.length > 0 && epScenes.every(sc => Boolean(sc.video_path));

    const stages = [
        { num: 1, label: '1. Story Bible', done: bibleApproved },
        { num: 2, label: '2. Character Sheets', done: allCharsApproved },
        { num: 3, label: '3. Episode Script', done: ep && ep.status !== 'pending' && ep.status !== 'script_review' },
        { num: 4, label: '4. Location & Prop Sheets', done: epSheetsReady },
        { num: 5, label: '5. Render & Assemble', done: ep?.status === 'completed', activeClips: epClipsDone },
    ];

    const stageNavHtml = `
        <div style="display:flex;gap:6px;flex-wrap:wrap;margin:12px 0 14px;padding:8px;background:rgba(0,0,0,0.25);border-radius:10px;border:1px solid rgba(255,255,255,0.06);">
            ${stages.map(st => {
                const isActive = _activeDramaStage === st.num;
                const borderCol = isActive ? '#00cec9' : (st.done ? 'rgba(0,184,148,0.45)' : 'rgba(255,255,255,0.1)');
                const bgCol = isActive ? 'rgba(0,206,201,0.18)' : (st.done ? 'rgba(0,184,148,0.1)' : 'rgba(255,255,255,0.03)');
                return `<button type="button" onclick="selectDramaStage(${st.num})" style="padding:7px 12px;border-radius:8px;border:1px solid ${borderCol};background:${bgCol};color:#fff;cursor:pointer;font-size:12px;font-weight:${isActive ? '700' : '600'};">${st.done ? '✅ ' : ''}${st.label}</button>`;
            }).join('')}
        </div>
    `;

    const seasonEpBarHtml = `
        <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px;align-items:center;">
            ${seasonNums.map(sn => `<button type="button" onclick="selectDramaSeason(${sn})" style="padding:5px 11px;border-radius:8px;border:1px solid ${sn === _activeSeasonNum ? '#a29bfe' : 'rgba(255,255,255,0.12)'};background:${sn === _activeSeasonNum ? 'rgba(162,155,254,0.22)' : 'rgba(255,255,255,0.04)'};color:#fff;cursor:pointer;font-size:12px;font-weight:700;">Season ${sn}</button>`).join('')}
            <button type="button" onclick="createNextDramaSeason('${s.id}')" style="padding:5px 11px;border-radius:8px;border:1px dashed rgba(0,206,201,0.5);background:rgba(0,206,201,0.08);color:#00cec9;cursor:pointer;font-size:12px;font-weight:600;">+ New Season</button>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:12px;">
            ${seasonEps.map(e => `<button type="button" onclick="selectDramaEpisode(${e.episode_number})" style="padding:5px 11px;border-radius:8px;border:1px solid ${e.episode_number === _activeEpisodeNum ? '#00cec9' : 'rgba(255,255,255,0.12)'};background:${e.episode_number === _activeEpisodeNum ? 'rgba(0,206,201,0.18)' : 'rgba(255,255,255,0.04)'};color:#fff;cursor:pointer;font-size:12px;">S${_activeSeasonNum} · Ep ${e.episode_number} (${escapeHtml(e.status)})</button>`).join('')}
        </div>
    `;

    let stageBodyHtml = '';
    if (_activeDramaStage === 1) {
        stageBodyHtml = `
            <div style="padding:14px;border-radius:12px;background:rgba(255,255,255,0.03);border:1px solid rgba(255,255,255,0.08);">
                <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
                    <h4 style="margin:0;color:#a29bfe;">Stage 1 · Story Bible &amp; Episode Outlines</h4>
                    <button type="button" class="btn-sm" onclick="saveDramaBible('${s.id}', true).then(() => selectDramaStage(2))" style="padding:7px 14px;border-radius:8px;border:none;background:#00b894;color:#fff;font-weight:600;cursor:pointer;">✅ Save &amp; Approve Story Bible →</button>
                </div>
                ${outlines.map((o, idx) => `
                    <div style="padding:8px;border-radius:8px;background:rgba(0,0,0,0.2);border:1px solid rgba(255,255,255,0.06);margin-bottom:8px;">
                        <div style="font-size:12px;font-weight:700;margin-bottom:4px;">Ep ${o.episode_number}: <input id="epOutlineTitle_${idx}" value="${escapeHtml(o.title || '')}" style="width:75%;font-size:12px;padding:3px 6px;"></div>
                        <textarea id="epOutlineSyn_${idx}" rows="2" style="width:100%;font-size:11px;">${escapeHtml(o.synopsis || '')}</textarea>
                    </div>
                `).join('')}
            </div>
        `;
    } else if (_activeDramaStage === 2) {
        stageBodyHtml = `
            <div style="padding:14px;border-radius:12px;background:rgba(255,255,255,0.03);border:1px solid rgba(255,255,255,0.08);">
                <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px;">
                    <div>
                        <h4 style="margin:0;color:#00cec9;">Stage 2 · Series Character Sheets</h4>
                        <div style="font-size:12px;color:${allCharsApproved ? '#00b894' : 'var(--text-muted)'};margin-top:2px;">
                            ${allCharsApproved ? '✅ All characters are saved &amp; locked on this Drama Series for all Seasons &amp; Episodes.' : 'Generate and approve each character sheet to lock them onto this Drama Series.'}
                        </div>
                    </div>
                    <div style="display:flex;gap:8px;">
                        <button type="button" class="btn-sm" onclick="genDramaCharSheet('${s.id}', null)" style="padding:7px 12px;border-radius:8px;border:1px solid #00cec9;background:rgba(0,206,201,0.12);color:#00cec9;cursor:pointer;">🎨 Generate All Sheets</button>
                        ${allCharsApproved ? `<button type="button" class="btn-sm" onclick="selectDramaStage(3)" style="padding:7px 14px;border-radius:8px;border:none;background:#00b894;color:#fff;font-weight:600;cursor:pointer;">Proceed to Episodes →</button>` : ''}
                    </div>
                </div>
                <div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:10px;">
                    ${chars.map((c, idx) => `
                        <div style="padding:10px;border-radius:10px;background:rgba(0,0,0,0.22);border:1px solid ${c.approved ? 'rgba(0,184,148,0.55)' : 'rgba(255,255,255,0.08)'};">
                            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
                                <strong style="font-size:13px;">${escapeHtml(c.name)} <span style="font-size:11px;color:#a29bfe;">(${escapeHtml(c.role)})</span></strong>
                                <span style="font-size:10px;padding:2px 7px;border-radius:99px;background:${c.approved ? 'rgba(0,184,148,0.18)' : 'rgba(253,203,110,0.16)'};color:${c.approved ? '#00b894' : '#fdcb6e'};">${c.approved ? '✅ Saved on Series' : 'Pending'}</span>
                            </div>
                            ${c.image_path ? `<img src="${getAssetUrl(c.image_path)}" style="width:100%;max-height:190px;object-fit:contain;border-radius:8px;margin-bottom:6px;background:#000;">` : ''}
                            <textarea id="charPrompt_${idx}" rows="2" style="width:100%;font-size:11px;margin-bottom:6px;">${escapeHtml(c.sheet_prompt || '')}</textarea>
                            <div style="display:flex;gap:6px;">
                                <button type="button" class="btn-sm" onclick="genDramaCharSheet('${s.id}', ${idx})" style="flex:1;padding:6px;border-radius:8px;border:1px solid rgba(0,206,201,0.35);background:rgba(0,206,201,0.12);color:#00cec9;cursor:pointer;">${c.image_path ? '♻️ Recreate' : '🎨 Generate'}</button>
                                <button type="button" class="btn-sm" onclick="approveDramaCharSheet('${s.id}', ${idx})" style="flex:1;padding:6px;border-radius:8px;border:none;background:#00b894;color:#fff;cursor:pointer;">${c.approved ? '✅ Locked' : '✅ Approve & Save'}</button>
                            </div>
                        </div>
                    `).join('')}
                </div>
            </div>
        `;
    } else if (_activeDramaStage === 3 && ep) {
        stageBodyHtml = `
            <div style="padding:14px;border-radius:12px;background:rgba(255,255,255,0.03);border:1px solid rgba(255,255,255,0.08);">
                ${seasonEpBarHtml}
                <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px;">
                    <h4 style="margin:0;">Stage 3 · S${_activeSeasonNum} Ep ${ep.episode_number}: ${escapeHtml(ep.title)}</h4>
                    <div style="display:flex;gap:8px;">
                        <button type="button" class="btn-sm" onclick="planDramaEpisode('${s.id}', ${ep.episode_number})" style="padding:7px 12px;border-radius:8px;border:none;background:#6c5ce7;color:#fff;cursor:pointer;">🎥 Run Director &amp; Scene Plan</button>
                        ${epScenes.length ? `<button type="button" class="btn-sm" onclick="saveDramaEpisodeScript('${s.id}', ${ep.episode_number}, true).then(() => selectDramaStage(4))" style="padding:7px 14px;border-radius:8px;border:none;background:#00b894;color:#fff;font-weight:600;cursor:pointer;">✅ Save &amp; Approve Script →</button>` : ''}
                    </div>
                </div>
                ${epScenes.length ? epScenes.map((sc, sIdx) => `
                    <div style="padding:8px;border-radius:8px;background:rgba(0,0,0,0.22);border:1px solid rgba(255,255,255,0.08);margin-bottom:8px;">
                        <div style="font-size:11px;font-weight:700;margin-bottom:4px;">Scene ${sc.scene_number} (${sc.duration}s) · ${escapeHtml(sc.location_name || '')} · Speaker: <input id="scSpeaker_${sIdx}" value="${escapeHtml(sc.dialogue_speaker || '')}" style="width:130px;font-size:11px;padding:2px 5px;"></div>
                        <input id="scDialogue_${sIdx}" value="${escapeHtml(sc.dialogue_line || '')}" placeholder="Dialogue line" style="width:100%;font-size:11px;margin-bottom:4px;">
                        <textarea id="scPrompt_${sIdx}" rows="2" style="width:100%;font-size:11px;">${escapeHtml(sc.visual_prompt || '')}</textarea>
                    </div>
                `).join('') : '<p style="font-size:12px;color:var(--text-muted);">Click "Run Director &amp; Scene Plan" to generate scenes, dialogues, locations, and props.</p>'}
            </div>
        `;
    } else if (_activeDramaStage === 4 && ep) {
        stageBodyHtml = `
            <div style="padding:14px;border-radius:12px;background:rgba(255,255,255,0.03);border:1px solid rgba(255,255,255,0.08);">
                ${seasonEpBarHtml}
                <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
                    <h4 style="margin:0;color:#00cec9;">Stage 4 · Episode Location &amp; Prop Sheets</h4>
                    <button type="button" class="btn-sm" onclick="selectDramaStage(5)" style="padding:7px 14px;border-radius:8px;border:none;background:#00b894;color:#fff;font-weight:600;cursor:pointer;">Proceed to Render →</button>
                </div>
                <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;">
                    <div>
                        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
                            <strong style="font-size:12px;">Location Sheets</strong>
                            <button type="button" class="btn-sm" onclick="genDramaEpisodeSheets('${s.id}', ${ep.episode_number}, 'location', null)" style="padding:4px 10px;font-size:11px;border-radius:6px;border:1px solid #00cec9;background:transparent;color:#00cec9;cursor:pointer;">Generate All</button>
                        </div>
                        ${epLocs.map((l, lIdx) => `
                            <div style="padding:8px;border-radius:8px;background:rgba(0,0,0,0.22);margin-bottom:8px;border:1px solid ${l.approved ? 'rgba(0,184,148,0.45)' : 'rgba(255,255,255,0.06)'};">
                                <div style="font-size:12px;font-weight:700;">${escapeHtml(l.name)} ${l.approved ? '✅' : ''}</div>
                                ${l.image_path ? `<img src="${getAssetUrl(l.image_path)}" style="width:100%;max-height:130px;object-fit:contain;margin:4px 0;background:#000;border-radius:6px;">` : ''}
                                <textarea id="locPrompt_${lIdx}" rows="2" style="width:100%;font-size:11px;">${escapeHtml(l.prompt || '')}</textarea>
                                <div style="display:flex;gap:6px;margin-top:4px;">
                                    <button type="button" class="btn-sm" onclick="genDramaEpisodeSheets('${s.id}', ${ep.episode_number}, 'location', ${lIdx})" style="flex:1;font-size:11px;padding:5px;">♻️ Recreate</button>
                                    <button type="button" class="btn-sm" onclick="approveDramaEpisodeSheet('${s.id}', ${ep.episode_number}, 'location', ${lIdx})" style="flex:1;font-size:11px;padding:5px;background:#00b894;color:#fff;border:none;">✅ Approve</button>
                                </div>
                            </div>
                        `).join('') || '<p style="font-size:12px;color:var(--text-muted);">No locations planned yet.</p>'}
                    </div>
                    <div>
                        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
                            <strong style="font-size:12px;">Prop Sheets</strong>
                            <button type="button" class="btn-sm" onclick="genDramaEpisodeSheets('${s.id}', ${ep.episode_number}, 'prop', null)" style="padding:4px 10px;font-size:11px;border-radius:6px;border:1px solid #00cec9;background:transparent;color:#00cec9;cursor:pointer;">Generate All</button>
                        </div>
                        ${epProps.map((p, pIdx) => `
                            <div style="padding:8px;border-radius:8px;background:rgba(0,0,0,0.22);margin-bottom:8px;border:1px solid ${p.approved ? 'rgba(0,184,148,0.45)' : 'rgba(255,255,255,0.06)'};">
                                <div style="font-size:12px;font-weight:700;">${escapeHtml(p.name)} ${p.approved ? '✅' : ''}</div>
                                ${p.image_path ? `<img src="${getAssetUrl(p.image_path)}" style="width:100%;max-height:130px;object-fit:contain;margin:4px 0;background:#000;border-radius:6px;">` : ''}
                                <textarea id="propPrompt_${pIdx}" rows="2" style="width:100%;font-size:11px;">${escapeHtml(p.prompt || '')}</textarea>
                                <div style="display:flex;gap:6px;margin-top:4px;">
                                    <button type="button" class="btn-sm" onclick="genDramaEpisodeSheets('${s.id}', ${ep.episode_number}, 'prop', ${pIdx})" style="flex:1;font-size:11px;padding:5px;">♻️ Recreate</button>
                                    <button type="button" class="btn-sm" onclick="approveDramaEpisodeSheet('${s.id}', ${ep.episode_number}, 'prop', ${pIdx})" style="flex:1;font-size:11px;padding:5px;background:#00b894;color:#fff;border:none;">✅ Approve</button>
                                </div>
                            </div>
                        `).join('') || '<p style="font-size:12px;color:var(--text-muted);">No props planned yet.</p>'}
                    </div>
                </div>
            </div>
        `;
    } else if (_activeDramaStage === 5 && ep) {
        stageBodyHtml = `
            <div style="padding:14px;border-radius:12px;background:rgba(255,255,255,0.03);border:1px solid rgba(255,255,255,0.08);">
                ${seasonEpBarHtml}
                <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px;">
                    <h4 style="margin:0;">Stage 5 · Render Scenes (ComfyUI) &amp; Final Assembly</h4>
                    <div style="display:flex;gap:8px;">
                        <button type="button" class="btn-sm" onclick="renderDramaEpisode('${s.id}', ${ep.episode_number}, null, null)" style="padding:7px 14px;border-radius:8px;border:none;background:#0984e3;color:#fff;font-weight:600;cursor:pointer;">🎬 Render All Scenes (ComfyUI)</button>
                        <button type="button" class="btn-sm" onclick="assembleDramaEpisode('${s.id}', ${ep.episode_number})" style="padding:7px 14px;border-radius:8px;border:none;background:#fdcb6e;color:#000;font-weight:700;cursor:pointer;">🏁 Assemble Final Episode</button>
                    </div>
                </div>
                ${ep.error ? `<div style="padding:10px;border-radius:8px;background:rgba(214,48,49,0.16);border:1px solid rgba(255,118,117,0.4);color:#ff7675;font-size:12px;margin-bottom:10px;">❌ ${escapeHtml(ep.error)}</div>` : ''}
                ${epScenes.map((sc, sIdx) => `
                    <div style="padding:10px;border-radius:8px;background:rgba(0,0,0,0.22);border:1px solid ${sc.approved ? 'rgba(0,184,148,0.45)' : 'rgba(255,255,255,0.08)'};margin-bottom:8px;">
                        <div style="font-size:12px;font-weight:700;margin-bottom:4px;">Scene ${sc.scene_number} (${sc.duration}s) · ${escapeHtml(sc.location_name || '')}</div>
                        <textarea id="scPrompt_${sIdx}" rows="2" style="width:100%;font-size:11px;margin-bottom:6px;">${escapeHtml(sc.visual_prompt || '')}</textarea>
                        ${sc.video_path ? `<video src="${getAssetUrl(sc.video_path)}" controls style="width:100%;max-height:220px;border-radius:8px;margin-bottom:6px;background:#000;"></video>` : ''}
                        <div style="display:flex;gap:6px;">
                            <button type="button" class="btn-sm" onclick="renderDramaEpisode('${s.id}', ${ep.episode_number}, ${sc.scene_number}, ${sIdx})" style="padding:6px 12px;border-radius:7px;border:1px solid rgba(0,206,201,0.35);background:rgba(0,206,201,0.12);color:#00cec9;cursor:pointer;">${sc.video_path ? '♻️ Regenerate Scene' : '🎞️ Render Scene'}</button>
                            <button type="button" class="btn-sm" onclick="approveDramaScene('${s.id}', ${ep.episode_number}, ${sc.scene_number})" style="padding:6px 12px;border-radius:7px;border:none;background:#00b894;color:#fff;cursor:pointer;">${sc.approved ? '✅ Approved' : 'Approve Scene'}</button>
                        </div>
                    </div>
                `).join('') || '<p style="font-size:12px;color:var(--text-muted);">Plan scenes in Stage 3 first.</p>'}
                ${ep.final_video_path ? `
                    <div style="margin-top:12px;padding:10px;border-radius:10px;background:rgba(0,184,148,0.1);border:1px solid rgba(0,184,148,0.35);">
                        <strong style="font-size:12px;color:#00b894;">✅ Final Assembled Episode</strong>
                        <video src="${getAssetUrl(ep.final_video_path)}" controls style="width:100%;max-height:320px;margin-top:6px;border-radius:8px;background:#000;"></video>
                    </div>
                ` : ''}
            </div>
        `;
    }

    ws.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;">
            <div>
                <h3 style="margin:0;">${escapeHtml(s.title)}</h3>
                <p style="font-size:12px;color:var(--text-muted);margin:2px 0 0;">${escapeHtml(bible.logline || s.premise)}</p>
            </div>
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                <span style="font-size:11px;padding:4px 10px;border-radius:99px;background:rgba(0,184,148,0.15);color:#00b894;font-weight:600;">${allCharsApproved ? '✅ Cast Saved on Series' : 'Cast Pending Approval'}</span>
                ${ep ? `<button type="button" id="dramaRunE2EBtn" onclick="runDramaEpisodeE2E('${s.id}', ${ep.episode_number})" style="padding:7px 14px;border-radius:8px;border:none;background:linear-gradient(135deg,#6c5ce7,#00cec9);color:#fff;font-weight:700;cursor:pointer;font-size:12px;">🚀 Run Full Episode E2E (S${_activeSeasonNum} · Ep ${ep.episode_number})</button>` : ''}
            </div>
        </div>
        ${stageNavHtml}
        ${stageBodyHtml}
    `;
}

async function saveDramaBible(seriesId, approve) {
    const s = _seriesCache.find(x => x.id === seriesId);
    if (!s) return;
    const bible = structuredClone(s.story_bible || {});
    (bible.characters || []).forEach((c, idx) => {
        const el = document.getElementById(`charPrompt_${idx}`);
        if (el) c.sheet_prompt = el.value.trim();
    });
    (bible.episodes_outline || []).forEach((o, idx) => {
        const tEl = document.getElementById(`epOutlineTitle_${idx}`);
        const sEl = document.getElementById(`epOutlineSyn_${idx}`);
        if (tEl) o.title = tEl.value.trim();
        if (sEl) o.synopsis = sEl.value.trim();
    });
    const res = await fetch(`${API_BASE}/series/${seriesId}/bible`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ story_bible: bible, approve }),
    });
    if (res.ok) await loadSeriesView();
}

async function genDramaCharSheet(seriesId, idx) {
    const promptEl = idx !== null ? document.getElementById(`charPrompt_${idx}`) : null;
    const res = await fetch(`${API_BASE}/series/${seriesId}/character-sheets`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ character_index: idx, sheet_prompt: promptEl ? promptEl.value.trim() : null }),
    });
    if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        alert('Sheet error: ' + (err.detail || res.status));
        return;
    }
    await loadSeriesView();
}

async function approveDramaCharSheet(seriesId, idx) {
    const res = await fetch(`${API_BASE}/series/${seriesId}/character-sheets/${idx}/approve`, { method: 'POST' });
    if (res.ok) await loadSeriesView();
}

async function createNextDramaSeason(seriesId) {
    const countStr = prompt('How many episodes for the next season?', '4');
    if (countStr === null) return;
    const epCount = Math.max(1, Math.min(20, parseInt(countStr, 10) || 4));
    const hint = prompt('Optional Season twist/direction (leave blank to auto-continue from Season finale):', '') || '';
    const res = await fetch(`${API_BASE}/series/${seriesId}/seasons`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ episode_count: epCount, season_premise: hint.trim() || null }),
    });
    if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        alert('Season creation error: ' + (err.detail || res.status));
        return;
    }
    const updated = await res.json();
    const seasons = (updated.episodes || []).map(e => e.season_number || 1);
    _activeSeasonNum = seasons.length ? Math.max(...seasons) : _activeSeasonNum + 1;
    _activeEpisodeNum = 1;
    await loadSeriesView();
}

async function planDramaEpisode(seriesId, epNum) {
    const res = await fetch(`${API_BASE}/series/${seriesId}/episodes/${epNum}/plan?season=${_activeSeasonNum}`, { method: 'POST' });
    if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        alert('Plan error: ' + (err.detail || res.status));
        return;
    }
    await loadSeriesView();
}

async function saveDramaEpisodeScript(seriesId, epNum, approve) {
    const s = _seriesCache.find(x => x.id === seriesId);
    const ep = s?.episodes?.find(e => (e.season_number || 1) === _activeSeasonNum && e.episode_number === epNum);
    if (!ep) return;
    const scJson = structuredClone(ep.script_json || {});
    (scJson.scenes || []).forEach((sc, idx) => {
        const sp = document.getElementById(`scSpeaker_${idx}`);
        const dl = document.getElementById(`scDialogue_${idx}`);
        const pr = document.getElementById(`scPrompt_${idx}`);
        if (sp) sc.dialogue_speaker = sp.value.trim();
        if (dl) sc.dialogue_line = dl.value.trim();
        if (pr) sc.visual_prompt = pr.value.trim();
    });
    const res = await fetch(`${API_BASE}/series/${seriesId}/episodes/${epNum}/script?season=${_activeSeasonNum}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ script_json: scJson, approve }),
    });
    if (res.ok) await loadSeriesView();
}

async function genDramaEpisodeSheets(seriesId, epNum, kind, idx) {
    const elId = kind === 'location' ? `locPrompt_${idx}` : `propPrompt_${idx}`;
    const pEl = idx !== null ? document.getElementById(elId) : null;
    const res = await fetch(`${API_BASE}/series/${seriesId}/episodes/${epNum}/sheets?season=${_activeSeasonNum}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ kind, item_index: idx, prompt: pEl ? pEl.value.trim() : null }),
    });
    if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        alert('Sheet error: ' + (err.detail || res.status));
        return;
    }
    await loadSeriesView();
}

async function approveDramaEpisodeSheet(seriesId, epNum, kind, idx) {
    const res = await fetch(`${API_BASE}/series/${seriesId}/episodes/${epNum}/sheets/approve?season=${_activeSeasonNum}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ kind, item_index: idx }),
    });
    if (res.ok) await loadSeriesView();
}

async function renderDramaEpisode(seriesId, epNum, sceneNum, sIdx) {
    const pEl = sIdx !== null ? document.getElementById(`scPrompt_${sIdx}`) : null;
    const res = await fetch(`${API_BASE}/series/${seriesId}/episodes/${epNum}/render?season=${_activeSeasonNum}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            scene_numbers: sceneNum ? [sceneNum] : null,
            edited_prompt: pEl ? pEl.value.trim() : null,
        }),
    });
    if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        alert('Render error: ' + (err.detail || res.status));
        return;
    }
    await loadSeriesView();
}

async function approveDramaScene(seriesId, epNum, sceneNum) {
    const res = await fetch(`${API_BASE}/series/${seriesId}/episodes/${epNum}/scenes/${sceneNum}/approve?season=${_activeSeasonNum}`, { method: 'POST' });
    if (res.ok) await loadSeriesView();
}

async function assembleDramaEpisode(seriesId, epNum) {
    const res = await fetch(`${API_BASE}/series/${seriesId}/episodes/${epNum}/assemble?season=${_activeSeasonNum}`, { method: 'POST' });
    if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        alert('Assembly error: ' + (err.detail || res.status));
        return;
    }
    await loadSeriesView();
}

async function runDramaEpisodeE2E(seriesId, epNum) {
    const btn = document.getElementById('dramaRunE2EBtn');
    const orig = btn ? btn.innerHTML : '';
    if (btn) { btn.disabled = true; btn.innerHTML = '<i class="ri-loader-4-line spin"></i> Running Full Episode E2E...'; }
    try {
        const res = await fetch(`${API_BASE}/series/${seriesId}/episodes/${epNum}/run-e2e?season=${_activeSeasonNum}`, { method: 'POST' });
        if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            throw new Error(err.detail || `HTTP ${res.status}`);
        }
        _activeDramaStage = 5;
        await loadSeriesView();
    } catch (err) {
        alert('Full Episode E2E failed: ' + err.message);
        await loadSeriesView();
    } finally {
        if (btn) { btn.disabled = false; btn.innerHTML = orig; }
    }
}




// ==================== QWEN DASHBOARD RUNTIME MONITOR ====================

let _qwenMonitorTimer = null;

function _renderQwenMonitorSnapshot(data) {
    if (!data) return;
    const gpuBadge = document.getElementById('qwenMonitorGpuBadge');
    const comfyBadge = document.getElementById('qwenMonitorComfyBadge');
    const jobsBadge = document.getElementById('qwenMonitorJobsBadge');
    const pill = document.getElementById('qwenMonitorStatusPill');
    const dashPill = document.getElementById('qwenDashStatusPill');
    const dashText = document.getElementById('qwenDashSummaryText');
    const alertsEl = document.getElementById('qwenMonitorAlerts');
    const ctxPanel = document.getElementById('qwenAgentContextPanel');

    const gpu = data.gpu || {};
    const temp = gpu.temperature_c != null ? `${gpu.temperature_c}°C` : '--';
    const pwr = gpu.power_draw_w != null ? `${Math.round(gpu.power_draw_w)}/${Math.round(gpu.power_limit_w || 0)}W` : '--';
    const vram = (gpu.vram_used_mb != null && gpu.vram_total_mb)
        ? `${(gpu.vram_used_mb / 1024).toFixed(1)}/${(gpu.vram_total_mb / 1024).toFixed(0)}GB`
        : '--';
    const gpuLabel = `${gpu.name ? gpu.name.replace('NVIDIA GeForce ', '') : 'GPU'} · ${temp} · ${pwr} · VRAM ${vram}`;
    if (gpuBadge) gpuBadge.textContent = gpuLabel;

    const comfy = data.comfyui || {};
    if (comfyBadge) {
        comfyBadge.textContent = comfy.online
            ? `ComfyUI: Online (${comfy.queue_running || 0} run / ${comfy.queue_pending || 0} queued)`
            : 'ComfyUI: Offline';
        comfyBadge.style.color = comfy.online ? '#00b894' : '#b2bec3';
    }

    const activeJobs = data.active_jobs || [];
    if (jobsBadge) {
        jobsBadge.textContent = `Jobs: ${activeJobs.length} active`;
        jobsBadge.style.color = activeJobs.length > 0 ? '#fdcb6e' : '#b2bec3';
    }
    if (dashText) {
        dashText.textContent = `${gpuLabel} · ${activeJobs.length} active job(s)`;
    }

    const alerts = data.alerts || [];
    const hasCritical = alerts.some(a => a.level === 'critical');
    const hasWarn = alerts.some(a => a.level === 'warning');
    const applyPillStyle = (el) => {
        if (!el) return;
        if (hasCritical) {
            el.textContent = 'Attention Needed';
            el.style.background = 'rgba(214, 48, 49, 0.2)';
            el.style.color = '#ff7675';
            el.style.borderColor = 'rgba(255, 118, 117, 0.4)';
        } else if (hasWarn) {
            el.textContent = 'Warning';
            el.style.background = 'rgba(253, 203, 110, 0.18)';
            el.style.color = '#fdcb6e';
            el.style.borderColor = 'rgba(253, 203, 110, 0.4)';
        } else if (activeJobs.length > 0) {
            el.textContent = 'Rendering';
            el.style.background = 'rgba(108, 92, 231, 0.22)';
            el.style.color = '#a29bfe';
            el.style.borderColor = 'rgba(162, 155, 254, 0.45)';
        } else {
            el.textContent = 'Nominal';
            el.style.background = 'rgba(0, 184, 148, 0.18)';
            el.style.color = '#00b894';
            el.style.borderColor = 'rgba(0, 184, 148, 0.35)';
        }
    };
    applyPillStyle(pill);
    applyPillStyle(dashPill);

    if (alertsEl) {
        alertsEl.innerHTML = alerts.map(a => {
            const color = a.level === 'critical' ? '#ff7675' : (a.level === 'warning' ? '#fdcb6e' : '#00b894');
            const bg = a.level === 'critical' ? 'rgba(214,48,49,0.12)' : (a.level === 'warning' ? 'rgba(253,203,110,0.10)' : 'rgba(0,184,148,0.08)');
            const icon = a.level === 'critical' ? 'ri-error-warning-fill' : (a.level === 'warning' ? 'ri-alert-line' : 'ri-checkbox-circle-line');
            return `<div style="display:flex;align-items:center;gap:8px;padding:6px 10px;border-radius:8px;background:${bg};color:${color};"><i class="${icon}"></i><span>${escapeHtml(a.message || '')}</span></div>`;
        }).join('');
    }

    if (ctxPanel) {
        const chHtml = (data.channels || []).map(c =>
            `<div style="padding:6px 8px;border-radius:8px;background:rgba(255,255,255,0.04);">
                <div style="color:#fff;font-weight:600;">${escapeHtml(c.handle || c.name)}</div>
                <div>engine: <code>${escapeHtml(c.video_engine)}</code> · ${escapeHtml(c.content_type || '')}${c.has_reference_sheets ? ' · 🖼️ sheets' : ''}</div>
            </div>`
        ).join('') || '<div>No channels yet.</div>';

        const runsHtml = (data.recent_runs || []).slice(0, 4).map(r => {
            const stColor = r.status === 'failed' ? '#ff7675' : (r.status === 'completed' ? '#00b894' : '#fdcb6e');
            return `<div style="padding:5px 8px;border-radius:8px;background:rgba(255,255,255,0.03);">
                <span style="color:${stColor};font-weight:600;">[${escapeHtml(r.status)}]</span> ${escapeHtml(r.title || 'Untitled')}
            </div>`;
        }).join('') || '<div>No recent runs.</div>';

        ctxPanel.innerHTML = `<div style="font-weight:600;color:#c7c2ff;">Channels</div>${chHtml}<div style="font-weight:600;color:#c7c2ff;margin-top:6px;">Recent Runs</div>${runsHtml}`;
    }
}

async function refreshQwenRuntimeMonitor(manual = false) {
    try {
        const res = await fetch(`${API_BASE}/system/qwen-monitor`);
        if (!res.ok) return;
        const data = await res.json();
        _renderQwenMonitorSnapshot(data);
    } catch (err) {
        if (manual) console.warn('Qwen runtime monitor refresh error:', err);
    }
}

function _renderQwenMonitorChat(history) {
    const log = document.getElementById('qwenMonitorChatLog');
    if (!log) return;
    if (!Array.isArray(history) || history.length === 0) {
        log.innerHTML = '<div style="font-size: 12.5px; color: var(--text-muted);">Click <strong>+ Start new video (guided)</strong> or type a message — Qwen will ask whether it is for an existing or new channel, generate character/environment sheets via ComfyUI, and queue your scenes &amp; video.</div>';
        return;
    }
    log.innerHTML = history.map((turn, idx) => {
        const isUser = turn.role === 'user';
        const actions = Array.isArray(turn.actions_taken) ? turn.actions_taken : [];
        const previews = Array.isArray(turn.preview_images) ? turn.preview_images : [];
        const audioPreviews = Array.isArray(turn.preview_audio) ? turn.preview_audio : [];
        const quickReplies = (idx === history.length - 1 && Array.isArray(turn.quick_replies)) ? turn.quick_replies : [];
        const uploadRole = (idx === history.length - 1 && turn.upload_request) ? String(turn.upload_request) : '';
        const actionPills = actions.map(a =>
            `<span style="display:inline-flex;align-items:center;gap:4px;padding:2px 8px;border-radius:999px;background:rgba(0,184,148,0.16);border:1px solid rgba(0,184,148,0.35);color:#55efc4;font-size:11px;"><i class="ri-flashlight-line"></i> ${escapeHtml(a.tool || 'action')}: ${escapeHtml(a.detail || '')}</span>`
        ).join(' ');
        const previewHtml = previews.map(p =>
            `<div style="display:inline-flex;flex-direction:column;align-items:center;gap:3px;margin-top:6px;"><img src="${escapeHtml(p.url || '')}" alt="${escapeHtml(p.role || 'sheet')}" style="width:96px;height:96px;object-fit:cover;border-radius:8px;border:1px solid rgba(255,255,255,0.15);"><span style="font-size:10px;color:#b2bec3;">${escapeHtml(p.role || '')}</span></div>`
        ).join(' ');
        const audioHtml = audioPreviews.map(a =>
            `<div style="margin-top:6px;"><audio controls src="${escapeHtml(a.url || '')}" style="height:30px;max-width:260px;"></audio></div>`
        ).join(' ');
        const quickHtml = quickReplies.map(qr => {
            const safe = JSON.stringify(String(qr)).replace(/"/g, '&quot;');
            return `<button type="button" onclick="quickAskQwenMonitor(${safe})" style="padding:4px 10px;border-radius:999px;border:1px solid rgba(162,155,254,0.4);background:rgba(162,155,254,0.14);color:#e0ddff;font-size:11px;cursor:pointer;">${escapeHtml(qr)}</button>`;
        }).join(' ');
        if (isUser) {
            return `<div style="align-self:flex-end;max-width:82%;padding:8px 12px;border-radius:12px 12px 2px 12px;background:rgba(108,92,231,0.28);border:1px solid rgba(162,155,254,0.35);color:#fff;font-size:12.5px;line-height:1.45;white-space:pre-wrap;"><div>${escapeHtml(turn.content || '')}</div>${previewHtml ? `<div style="display:flex;flex-wrap:wrap;gap:8px;">${previewHtml}</div>` : ''}${audioHtml}</div>`;
        }
        const uploadBtnHtml = uploadRole
            ? `<div style="margin-top:8px;"><button type="button" onclick="triggerQwenUpload('${escapeHtml(uploadRole)}')" style="padding:6px 12px;border-radius:8px;border:1px solid rgba(0,184,148,0.45);background:rgba(0,184,148,0.18);color:#55efc4;font-size:12px;font-weight:600;cursor:pointer;"><i class="ri-upload-2-line"></i> Upload ${escapeHtml(uploadRole)} file</button></div>`
            : '';
        const speakText = JSON.stringify(String(turn.content || '')).replace(/"/g, '&quot;');
        return `<div style="align-self:flex-start;max-width:88%;padding:9px 13px;border-radius:12px 12px 12px 2px;background:rgba(255,255,255,0.05);border:1px solid rgba(255,255,255,0.1);color:#e2e8f0;font-size:12.5px;line-height:1.5;white-space:pre-wrap;"><div><strong style="color:#a29bfe;">Qwen</strong> · ${escapeHtml(turn.content || '')} <button type="button" onclick="speakQwenText(${speakText})" title="Listen via local Kokoro TTS" style="margin-left:6px;padding:1px 6px;border-radius:6px;border:1px solid rgba(255,255,255,0.12);background:transparent;color:#a29bfe;font-size:11px;cursor:pointer;"><i class="ri-volume-up-line"></i></button></div>${actionPills ? `<div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:6px;">${actionPills}</div>` : ''}${previewHtml ? `<div style="display:flex;flex-wrap:wrap;gap:8px;">${previewHtml}</div>` : ''}${uploadBtnHtml}${quickHtml ? `<div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:8px;">${quickHtml}</div>` : ''}</div>`;
    }).join('');
    log.scrollTop = log.scrollHeight;
}

async function loadQwenMonitorHistory() {
    try {
        const res = await fetch(`${API_BASE}/system/qwen-monitor/history`);
        if (!res.ok) return;
        const data = await res.json();
        _renderQwenMonitorChat(data.history || []);
    } catch (_) {}
}

async function clearQwenMonitorChat() {
    try {
        const res = await fetch(`${API_BASE}/system/qwen-monitor/history`, { method: 'DELETE' });
        if (res.ok) {
            _renderQwenMonitorChat([]);
        }
    } catch (_) {}
}

let _qwenPendingUploadRole = 'reference';

function triggerQwenUpload(role = 'reference') {
    _qwenPendingUploadRole = role || 'reference';
    const fileInput = document.getElementById('qwenMonitorFileInput');
    if (fileInput) fileInput.click();
}

async function uploadQwenMonitorImages(fileList) {
    if (!fileList || !fileList.length) return;
    const role = _qwenPendingUploadRole || 'reference';
    const fileInput = document.getElementById('qwenMonitorFileInput');
    const log = document.getElementById('qwenMonitorChatLog');

    for (const file of Array.from(fileList)) {
        try {
            const dataUrl = await new Promise((resolve, reject) => {
                const reader = new FileReader();
                reader.onload = () => resolve(reader.result);
                reader.onerror = () => reject(new Error('Failed to read file'));
                reader.readAsDataURL(file);
            });
            const res = await fetch(`${API_BASE}/system/qwen-monitor/upload`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    file_base64: dataUrl,
                    filename: file.name,
                    role,
                }),
            });
            const data = await res.json();
            if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
            if (Array.isArray(data.history)) {
                _renderQwenMonitorChat(data.history);
            }
        } catch (err) {
            if (log) {
                const errEl = document.createElement('div');
                errEl.style.cssText = 'align-self:flex-start;padding:7px 11px;border-radius:10px;background:rgba(214,48,49,0.16);color:#ff7675;font-size:12px;';
                errEl.textContent = `❌ Upload failed (${file.name}): ${err.message}`;
                log.appendChild(errEl);
                log.scrollTop = log.scrollHeight;
            }
        }
    }
    if (fileInput) fileInput.value = '';
}

let _qwenSpeechRec = null;
function toggleQwenMic() {
    const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    const btn = document.getElementById('qwenMonitorMicBtn');
    const inp = document.getElementById('qwenMonitorQuestion');
    if (!SpeechRecognition) {
        alert('Voice input requires Chrome/Edge Web Speech API.');
        return;
    }
    if (_qwenSpeechRec) {
        _qwenSpeechRec.stop();
        _qwenSpeechRec = null;
        if (btn) btn.style.color = '';
        return;
    }
    const rec = new SpeechRecognition();
    rec.lang = 'en-US';
    rec.interimResults = false;
    rec.onresult = (evt) => {
        const transcript = evt.results?.[0]?.[0]?.transcript || '';
        if (inp && transcript) {
            inp.value = transcript;
            askQwenRuntimeMonitor();
        }
    };
    rec.onend = () => {
        _qwenSpeechRec = null;
        if (btn) btn.style.color = '';
    };
    _qwenSpeechRec = rec;
    if (btn) btn.style.color = '#ff7675';
    rec.start();
}

async function speakQwenText(text) {
    try {
        const res = await fetch(`${API_BASE}/system/qwen-monitor/tts`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ text, voice: 'af_heart' }),
        });
        if (!res.ok) return;
        const data = await res.json();
        if (data.url) {
            const audio = new Audio(data.url);
            audio.play().catch(() => {});
        }
    } catch (_) {}
}

function quickAskQwenMonitor(promptText) {
    const inp = document.getElementById('qwenMonitorQuestion');
    if (inp) inp.value = promptText;
    askQwenRuntimeMonitor();
}

async function askQwenRuntimeMonitor() {
    const inp = document.getElementById('qwenMonitorQuestion');
    const btn = document.getElementById('qwenMonitorAskBtn');
    const log = document.getElementById('qwenMonitorChatLog');
    const autoApplyEl = document.getElementById('qwenMonitorAutoApply');
    const question = (inp ? inp.value : '').trim();
    if (!question) return;

    if (inp) inp.value = '';
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="ri-loader-4-line spin"></i> Thinking...';
    }
    if (log) {
        const thinking = document.createElement('div');
        thinking.id = 'qwenMonitorPendingBubble';
        thinking.style.cssText = 'align-self:flex-start;padding:7px 11px;border-radius:10px;background:rgba(162,155,254,0.1);color:#c7c2ff;font-size:12px;';
        thinking.textContent = `You: ${question}\nQwen is inspecting runtime & thinking...`;
        log.appendChild(thinking);
        log.scrollTop = log.scrollHeight;
    }

    try {
        const res = await fetch(`${API_BASE}/system/qwen-monitor/ask`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                question,
                auto_apply: autoApplyEl ? !!autoApplyEl.checked : true,
            }),
        });
        const rawText = await res.text();
        let data = {};
        try {
            data = rawText ? JSON.parse(rawText) : {};
        } catch (_) {
            throw new Error(rawText || `HTTP ${res.status}`);
        }
        if (!res.ok) {
            throw new Error(data.detail || `HTTP ${res.status}`);
        }
        if (data.snapshot) _renderQwenMonitorSnapshot(data.snapshot);
        if (Array.isArray(data.history)) {
            _renderQwenMonitorChat(data.history);
        }
        const applied = data.applied || {};
        if ((applied.actions_taken || []).length) {
            await refreshQwenRuntimeMonitor();
            if (typeof fetchPipeline === 'function') fetchPipeline();
        }
    } catch (err) {
        const pending = document.getElementById('qwenMonitorPendingBubble');
        if (pending) pending.remove();
        if (log) {
            const errEl = document.createElement('div');
            errEl.style.cssText = 'align-self:flex-start;padding:7px 11px;border-radius:10px;background:rgba(214,48,49,0.16);color:#ff7675;font-size:12px;';
            errEl.textContent = `❌ Qwen error: ${err.message}`;
            log.appendChild(errEl);
            log.scrollTop = log.scrollHeight;
        }
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = '<i class="ri-send-plane-2-fill"></i> Send';
        }
    }
}

document.addEventListener('DOMContentLoaded', () => {
    refreshQwenRuntimeMonitor();
    loadQwenMonitorHistory();
    if (_qwenMonitorTimer) clearInterval(_qwenMonitorTimer);
    _qwenMonitorTimer = setInterval(() => {
        const dash = document.getElementById('view-dashboard');
        const qwenView = document.getElementById('view-qwen');
        if ((dash && dash.style.display !== 'none') || (qwenView && qwenView.style.display !== 'none')) {
            refreshQwenRuntimeMonitor();
        }
    }, 12000);
});

// ======================== QUOTE & CHANNEL OVERLAY TAB ========================
let _overlaySourceUrl = '';

function _setOverlaySourcePreview(url) {
    _overlaySourceUrl = url || '';
    const videoEl = document.getElementById('overlaySourcePreview');
    const emptyEl = document.getElementById('overlaySourceEmpty');
    if (!videoEl || !emptyEl) return;
    if (_overlaySourceUrl) {
        videoEl.src = _overlaySourceUrl;
        videoEl.style.display = 'block';
        emptyEl.style.display = 'none';
    } else {
        videoEl.removeAttribute('src');
        videoEl.style.display = 'none';
        emptyEl.style.display = 'block';
    }
}

async function loadOverlayView() {
    const vidSel = document.getElementById('overlayExistingVideo');
    const chSel = document.getElementById('overlayChannelSelect');
    try {
        const [contentRes, chRes] = await Promise.all([
            fetch(`${API_BASE}/content/?limit=60`),
            fetch(`${API_BASE}/channels/`),
        ]);
        if (vidSel && contentRes.ok) {
            const items = await contentRes.json();
            const prev = vidSel.value;
            vidSel.innerHTML = '<option value="">-- Select a generated video or upload below --</option>';
            (Array.isArray(items) ? items : []).forEach(item => {
                const assets = Array.isArray(item.assets) ? item.assets : [];
                const vidAsset = assets.find(a => a.asset_type === 'video' && a.path) || assets.find(a => a.asset_type === 'final_video' && a.path);
                const rawPath = item.final_video_path || (vidAsset ? vidAsset.path : '');
                const url = rawPath ? toAssetUrl(rawPath) : '';
                if (!url) return;
                const opt = document.createElement('option');
                opt.value = url;
                opt.textContent = `${item.title || 'Untitled'} (${item.status || 'done'})`;
                vidSel.appendChild(opt);
            });
            if (prev) vidSel.value = prev;
        }
        if (chSel && chRes.ok) {
            const channels = await chRes.json();
            const prevCh = chSel.value;
            chSel.innerHTML = '<option value="">-- Pick saved channel --</option>';
            (Array.isArray(channels) ? channels : []).forEach(ch => {
                const opt = document.createElement('option');
                opt.value = (ch.brand_handle || ch.name || '').trim();
                opt.textContent = ch.brand_handle ? `${ch.name} (${ch.brand_handle})` : ch.name;
                chSel.appendChild(opt);
            });
            if (prevCh) chSel.value = prevCh;
        }
    } catch (err) {
        console.warn('Failed to populate overlay lists:', err);
    }
}

function onOverlayExistingVideoChange() {
    const sel = document.getElementById('overlayExistingVideo');
    const statusEl = document.getElementById('overlayUploadStatus');
    if (!sel) return;
    if (sel.value) {
        _setOverlaySourcePreview(sel.value);
        if (statusEl) statusEl.textContent = '';
    }
}

function onOverlayChannelPick() {
    const sel = document.getElementById('overlayChannelSelect');
    const input = document.getElementById('overlayChannelName');
    if (sel && input && sel.value) {
        input.value = sel.value;
    }
}

async function uploadOverlayVideoFile(inputEl) {
    const file = inputEl && inputEl.files ? inputEl.files[0] : null;
    const statusEl = document.getElementById('overlayUploadStatus');
    if (!file) return;
    if (statusEl) statusEl.textContent = `Uploading ${file.name}...`;
    try {
        const res = await fetch(`${API_BASE}/video-overlay/upload?filename=${encodeURIComponent(file.name)}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/octet-stream' },
            body: file,
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
        const sel = document.getElementById('overlayExistingVideo');
        if (sel) sel.value = '';
        _setOverlaySourcePreview(data.url);
        if (statusEl) statusEl.textContent = `✅ Uploaded (${data.duration}s): ${data.filename}`;
    } catch (err) {
        if (statusEl) statusEl.textContent = `❌ Upload failed: ${err.message}`;
    }
}

async function applyQuoteOverlay() {
    const btn = document.getElementById('overlayApplyBtn');
    const statusEl = document.getElementById('overlayApplyStatus');
    const quoteText = (document.getElementById('overlayQuoteText')?.value || '').trim();
    const channelName = (document.getElementById('overlayChannelName')?.value || '').trim();
    const captionStyle = document.getElementById('overlayCaptionStyle')?.value || 'quote_minimal';

    if (!_overlaySourceUrl) {
        if (statusEl) statusEl.textContent = '❌ Please select or upload a video first.';
        return;
    }
    if (!quoteText && !channelName) {
        if (statusEl) statusEl.textContent = '❌ Enter a quote, a channel name, or both.';
        return;
    }

    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="ri-loader-4-line"></i> Rendering...';
    }
    if (statusEl) statusEl.textContent = 'Burning quote & channel overlay...';

    try {
        const res = await fetch(`${API_BASE}/video-overlay/apply`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                source_video_url: _overlaySourceUrl,
                quote_text: quoteText,
                channel_name: channelName,
                caption_style: captionStyle,
            }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);

        const resultCard = document.getElementById('overlayResultCard');
        const resultVid = document.getElementById('overlayResultPreview');
        const dlLink = document.getElementById('overlayDownloadLink');
        if (resultVid) resultVid.src = data.url;
        if (dlLink) {
            dlLink.href = data.url;
            dlLink.setAttribute('download', data.filename || 'overlaid_video.mp4');
        }
        if (resultCard) resultCard.style.display = 'block';
        if (statusEl) statusEl.textContent = `✅ Ready: ${data.filename}`;
    } catch (err) {
        if (statusEl) statusEl.textContent = `❌ Overlay failed: ${err.message}`;
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = '<i class="ri-magic-line"></i> Apply Overlay';
        }
    }
}

// ======================== MERGE VIDEOS TAB ========================
let _mergeClips = []; // [{ url, label }]
let _lastMergedUrl = '';

async function loadMergeView() {
    const sel = document.getElementById('mergeExistingVideo');
    if (!sel) return;
    try {
        const res = await fetch(`${API_BASE}/content/?limit=60`);
        if (!res.ok) return;
        const items = await res.json();
        const prev = sel.value;
        sel.innerHTML = '<option value="">-- Select a generated video --</option>';
        (Array.isArray(items) ? items : []).forEach(item => {
            const assets = Array.isArray(item.assets) ? item.assets : [];
            const vidAsset = assets.find(a => a.asset_type === 'video' && a.path) || assets.find(a => a.asset_type === 'final_video' && a.path);
            const rawPath = item.final_video_path || (vidAsset ? vidAsset.path : '');
            const url = rawPath ? toAssetUrl(rawPath) : '';
            if (!url) return;
            const opt = document.createElement('option');
            opt.value = url;
            opt.textContent = `${item.title || 'Untitled'} (${item.status || 'done'})`;
            sel.appendChild(opt);
        });
        if (prev) sel.value = prev;
    } catch (err) {
        console.warn('Failed to load videos for merge:', err);
    }
    renderMergeClipList();
}

function addExistingVideoToMerge() {
    const sel = document.getElementById('mergeExistingVideo');
    if (!sel || !sel.value) return;
    const label = sel.options[sel.selectedIndex]?.textContent || sel.value;
    _mergeClips.push({ url: sel.value, label });
    renderMergeClipList();
}

async function uploadMergeVideoFiles(inputEl) {
    const files = inputEl && inputEl.files ? Array.from(inputEl.files) : [];
    const statusEl = document.getElementById('mergeUploadStatus');
    if (!files.length) return;
    let uploaded = 0;
    for (const file of files) {
        if (statusEl) statusEl.textContent = `Uploading ${file.name} (${uploaded + 1}/${files.length})...`;
        try {
            const res = await fetch(`${API_BASE}/video-overlay/upload?filename=${encodeURIComponent(file.name)}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/octet-stream' },
                body: file,
            });
            const data = await res.json();
            if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
            _mergeClips.push({ url: data.url, label: `${file.name} (${data.duration}s)` });
            uploaded += 1;
            renderMergeClipList();
        } catch (err) {
            if (statusEl) statusEl.textContent = `❌ Upload failed (${file.name}): ${err.message}`;
            return;
        }
    }
    if (statusEl) statusEl.textContent = `✅ Added ${uploaded} video(s) to merge list.`;
    inputEl.value = '';
}

function moveMergeClip(idx, delta) {
    const nextIdx = idx + delta;
    if (nextIdx < 0 || nextIdx >= _mergeClips.length) return;
    const tmp = _mergeClips[idx];
    _mergeClips[idx] = _mergeClips[nextIdx];
    _mergeClips[nextIdx] = tmp;
    renderMergeClipList();
}

function removeMergeClip(idx) {
    _mergeClips.splice(idx, 1);
    renderMergeClipList();
}

function clearMergeClips() {
    _mergeClips = [];
    renderMergeClipList();
}

function renderMergeClipList() {
    const listEl = document.getElementById('mergeClipList');
    const countEl = document.getElementById('mergeClipCount');
    if (countEl) countEl.textContent = String(_mergeClips.length);
    if (!listEl) return;
    if (!_mergeClips.length) {
        listEl.innerHTML = '<div style="padding: 20px; text-align: center; border-radius: 10px; background: rgba(255,255,255,0.03); border: 1px dashed rgba(255,255,255,0.1); color: var(--text-muted); font-size: 12px;">Add at least 2 videos above to build your merge sequence.</div>';
        return;
    }
    listEl.innerHTML = _mergeClips.map((clip, idx) => `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:8px 12px;border-radius:10px;background:rgba(255,255,255,0.05);border:1px solid rgba(255,255,255,0.1);">
            <div style="font-size:12px;color:#e2e8f0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
                <strong style="color:#a29bfe;">#${idx + 1}</strong> ${escapeHtml(clip.label)}
            </div>
            <div style="display:flex;gap:4px;flex-shrink:0;">
                <button type="button" onclick="moveMergeClip(${idx}, -1)" ${idx === 0 ? 'disabled' : ''} title="Move Up" style="padding:3px 7px;border-radius:6px;border:1px solid rgba(255,255,255,0.12);background:rgba(255,255,255,0.05);color:#fff;font-size:11px;cursor:pointer;">↑</button>
                <button type="button" onclick="moveMergeClip(${idx}, 1)" ${idx === _mergeClips.length - 1 ? 'disabled' : ''} title="Move Down" style="padding:3px 7px;border-radius:6px;border:1px solid rgba(255,255,255,0.12);background:rgba(255,255,255,0.05);color:#fff;font-size:11px;cursor:pointer;">↓</button>
                <button type="button" onclick="removeMergeClip(${idx})" title="Remove" style="padding:3px 7px;border-radius:6px;border:1px solid rgba(255,118,117,0.35);background:rgba(255,118,117,0.15);color:#ff7675;font-size:11px;cursor:pointer;">×</button>
            </div>
        </div>
    `).join('');
}

async function mergeSelectedVideos() {
    const btn = document.getElementById('mergeApplyBtn');
    const statusEl = document.getElementById('mergeStatus');
    if (_mergeClips.length < 2) {
        if (statusEl) statusEl.textContent = '❌ Add at least 2 videos to merge.';
        return;
    }
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="ri-loader-4-line"></i> Merging...';
    }
    if (statusEl) statusEl.textContent = `Merging ${_mergeClips.length} clips...`;
    try {
        const res = await fetch(`${API_BASE}/video-overlay/merge`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ source_video_urls: _mergeClips.map(c => c.url) }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);

        _lastMergedUrl = data.url;
        const vid = document.getElementById('mergeResultPreview');
        const empty = document.getElementById('mergeResultEmpty');
        const actions = document.getElementById('mergeResultActions');
        const dl = document.getElementById('mergeDownloadLink');
        if (vid) {
            vid.src = data.url;
            vid.style.display = 'block';
        }
        if (empty) empty.style.display = 'none';
        if (actions) actions.style.display = 'flex';
        if (dl) {
            dl.href = data.url;
            dl.setAttribute('download', data.filename || 'merged_video.mp4');
        }
        if (statusEl) statusEl.textContent = `✅ Merged (${data.duration}s): ${data.filename}`;
    } catch (err) {
        if (statusEl) statusEl.textContent = `❌ Merge failed: ${err.message}`;
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = '<i class="ri-stack-line"></i> Merge Videos';
        }
    }
}

function sendMergedToOverlay() {
    if (!_lastMergedUrl) return;
    switchTab(document.getElementById('nav-overlay'), 'overlay');
    _setOverlaySourcePreview(_lastMergedUrl);
    const statusEl = document.getElementById('overlayUploadStatus');
    if (statusEl) statusEl.textContent = '✅ Loaded merged video from Merge Videos tab.';
}

// ======================== LONG-FORM VIDEO STUDIO ========================
let _currentLongformProjectId = '';

function onLongformFormatChange() {
    const fmt = document.getElementById('lfFormat')?.value || 'longform';
    const valEl = document.getElementById('lfRuntimeVal');
    const unitEl = document.getElementById('lfRuntimeUnit');
    if (!valEl || !unitEl) return;
    if (fmt === 'shorts') {
        unitEl.value = 'seconds';
        valEl.value = 45;
    } else if (fmt === 'standard') {
        unitEl.value = 'minutes';
        valEl.value = 2;
    } else {
        unitEl.value = 'minutes';
        valEl.value = 7;
    }
}

async function loadLongformView() {
    const sel = document.getElementById('lfSavedProjects');
    if (!sel) return;
    try {
        const res = await fetch(`${API_BASE}/longform/`);
        if (!res.ok) return;
        const items = await res.json();
        sel.innerHTML = '<option value="">-- Load Saved Project --</option>';
        (Array.isArray(items) ? items : []).forEach(p => {
            const opt = document.createElement('option');
            opt.value = p.project_id;
            opt.textContent = `${p.title} [${p.video_format} · ${p.status}]`;
            sel.appendChild(opt);
        });
    } catch (err) {
        console.warn('Failed to load long-form projects:', err);
    }
}

function _renderLongformState(state) {
    _currentLongformProjectId = state.project_id || '';
    const produceBtn = document.getElementById('lfProduceBtn');
    if (produceBtn) produceBtn.disabled = !_currentLongformProjectId;

    const summaryEl = document.getElementById('lfSummaryBox');
    const rp = state.runtime_plan || {};
    const sp = state.screenplay || {};
    if (summaryEl) {
        summaryEl.innerHTML = `
            <div style="padding:10px 12px;border-radius:10px;background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.08);">
                <div><strong>${escapeHtml(sp.title || state.project_id)}</strong> · Status: <span style="color:#55efc4;">${escapeHtml(state.status)}</span></div>
                <div style="margin-top:4px;">Planned: <strong>${rp.planned_runtime_seconds || 0}s</strong> / Target: ${rp.target_runtime_seconds || 0}s (±${rp.tolerance_seconds || 10}s)</div>
                <div style="margin-top:4px;color:var(--text-muted);">${escapeHtml(rp.recommendation || '')}</div>
            </div>
        `;
    }

    const qaBox = document.getElementById('lfQaBox');
    const qa = state.qa_report;
    if (qaBox) {
        if (qa) {
            qaBox.style.display = 'block';
            const color = qa.passed ? '#55efc4' : '#ff7675';
            const approveBtn = (qa.approval_required && !qa.export_approved)
                ? `<button type="button" onclick="approveLongformExport('${escapeHtml(state.project_id)}')" class="btn-sm" style="margin-top:8px;padding:6px 12px;border-radius:8px;background:rgba(253,203,110,0.2);border:1px solid rgba(253,203,110,0.5);color:#ffeaa7;cursor:pointer;">Approve Export Anyway</button>`
                : '';
            const findingsHtml = (qa.findings || []).map(f => `<div>• [${escapeHtml(f.severity)}] ${escapeHtml(f.check_name)}: ${escapeHtml(f.message)}</div>`).join('');
            qaBox.innerHTML = `
                <div style="padding:10px 12px;border-radius:10px;background:rgba(255,255,255,0.04);border:1px solid ${color};font-size:12px;">
                    <strong style="color:${color};">QA ${qa.passed ? 'PASSED' : 'FLAGGED'}</strong> · Actual: ${qa.actual_runtime_seconds}s · Export Approved: ${qa.export_approved ? 'Yes' : 'No'}
                    ${findingsHtml}
                    ${approveBtn}
                </div>
            `;
        } else {
            qaBox.style.display = 'none';
        }
    }

    const expBox = document.getElementById('lfExportBox');
    const exp = state.export_package;
    if (expBox) {
        if (exp && exp.video_path) {
            expBox.style.display = 'block';
            const vid = document.getElementById('lfResultVideo');
            const meta = document.getElementById('lfYoutubeMeta');
            if (vid) vid.src = toAssetUrl(exp.video_path);
            if (meta) meta.textContent = `Title: ${exp.title}\n\n${exp.description}`;
        } else {
            expBox.style.display = 'none';
        }
    }

    const shotsBox = document.getElementById('lfShotsBox');
    const shots = (state.shot_plan && state.shot_plan.shots) || [];
    if (shotsBox) {
        shotsBox.innerHTML = shots.map(sh => `
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:8px 10px;border-radius:10px;background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.08);font-size:12px;">
                <div style="overflow:hidden;text-overflow:ellipsis;">
                    <strong style="color:#a29bfe;">${escapeHtml(sh.shot_id)}</strong> [${escapeHtml(sh.screenplay_beat)}] · ${sh.actual_duration_s || sh.target_duration_s}s · ${sh.approved ? '✅' : '⏳'}
                    <div style="color:var(--text-muted);font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escapeHtml(sh.camera_direction)}</div>
                </div>
                <button type="button" onclick="retryLongformShot('${escapeHtml(state.project_id)}', '${escapeHtml(sh.shot_id)}')" style="padding:4px 9px;border-radius:6px;border:1px solid rgba(255,255,255,0.14);background:rgba(255,255,255,0.05);color:#fff;font-size:11px;cursor:pointer;flex-shrink:0;">Retry</button>
            </div>
        `).join('');
    }
}

async function loadLongformProject(projectId) {
    if (!projectId) return;
    const res = await fetch(`${API_BASE}/longform/${encodeURIComponent(projectId)}`);
    if (res.ok) _renderLongformState(await res.json());
}

async function planLongformProject() {
    const statusEl = document.getElementById('lfStatus');
    const btn = document.getElementById('lfPlanBtn');
    const payload = {
        title: (document.getElementById('lfTitle')?.value || '').trim() || 'Untitled Long-form Project',
        topic: (document.getElementById('lfTopic')?.value || '').trim(),
        video_format: document.getElementById('lfFormat')?.value || 'longform',
        target_runtime_value: Number(document.getElementById('lfRuntimeVal')?.value || 7),
        runtime_unit: document.getElementById('lfRuntimeUnit')?.value || 'minutes',
        tolerance_seconds: Number(document.getElementById('lfTolerance')?.value || 10),
        aspect_ratio: document.getElementById('lfAspectRatio')?.value || '16:9',
        resolution: document.getElementById('lfResolution')?.value || '1080p',
        fps: Number(document.getElementById('lfFps')?.value || 24),
        visual_style: (document.getElementById('lfStyle')?.value || 'cinematic_documentary').trim(),
        audience: (document.getElementById('lfAudience')?.value || 'general').trim(),
        language: (document.getElementById('lfLanguage')?.value || 'en').trim(),
    };
    if (!payload.topic) {
        if (statusEl) statusEl.textContent = '❌ Enter a story/topic prompt first.';
        return;
    }
    if (btn) btn.disabled = true;
    if (statusEl) statusEl.textContent = 'Directing screenplay & planning shots...';
    try {
        const res = await fetch(`${API_BASE}/longform/plan`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
        _renderLongformState(data);
        loadLongformView();
        if (statusEl) statusEl.textContent = `✅ Planned ${data.shot_plan.shots.length} shots.`;
    } catch (err) {
        if (statusEl) statusEl.textContent = `❌ Plan failed: ${err.message}`;
    } finally {
        if (btn) btn.disabled = false;
    }
}

let _lfPollTimer = null;

async function produceLongformProject() {
    if (!_currentLongformProjectId) return;
    const statusEl = document.getElementById('lfStatus');
    const btn = document.getElementById('lfProduceBtn');
    if (btn) btn.disabled = true;
    if (statusEl) statusEl.textContent = 'Starting background production (resumable)...';
    try {
        const res = await fetch(`${API_BASE}/longform/${encodeURIComponent(_currentLongformProjectId)}/produce?background=true`, { method: 'POST' });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
        _renderLongformState(data);
        if (_lfPollTimer) clearInterval(_lfPollTimer);
        _lfPollTimer = setInterval(async () => {
            const pRes = await fetch(`${API_BASE}/longform/${encodeURIComponent(_currentLongformProjectId)}`);
            if (!pRes.ok) return;
            const st = await pRes.json();
            _renderLongformState(st);
            const prog = st.progress || {};
            if (statusEl) statusEl.textContent = `Status: ${st.status} (${prog.completed_shots || 0}/${prog.total_shots || 0} shots, ${prog.percent || 0}%)`;
            if (['completed', 'awaiting_approval', 'failed'].includes(st.status)) {
                clearInterval(_lfPollTimer);
                _lfPollTimer = null;
                if (btn) btn.disabled = false;
                if (st.status === 'failed' && statusEl) {
                    statusEl.textContent = `❌ Production failed: ${st.error || 'unknown error'}`;
                }
            }
        }, 3000);
    } catch (err) {
        if (statusEl) statusEl.textContent = `❌ Production failed: ${err.message}`;
        if (btn) btn.disabled = false;
    }
}

async function retryLongformShot(projectId, shotId) {
    const statusEl = document.getElementById('lfStatus');
    if (statusEl) statusEl.textContent = `Retrying shot ${shotId}...`;
    const res = await fetch(`${API_BASE}/longform/${encodeURIComponent(projectId)}/shots/${encodeURIComponent(shotId)}/retry`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
    });
    if (res.ok) {
        await loadLongformProject(projectId);
        if (statusEl) statusEl.textContent = `✅ Retried shot ${shotId}.`;
    }
}

async function approveLongformExport(projectId) {
    const res = await fetch(`${API_BASE}/longform/${encodeURIComponent(projectId)}/approve-export`, { method: 'POST' });
    if (res.ok) _renderLongformState(await res.json());
}

// ======================== ASSETS LIBRARY BROWSER ========================
let _assetsLibraryData = null;
let _assetsLibraryScope = 'all';

function setAssetsLibraryScope(btnEl, scope) {
    _assetsLibraryScope = scope || 'all';
    document.querySelectorAll('.assets-filter-btn').forEach(b => {
        const active = b === btnEl;
        b.style.border = active ? '1px solid rgba(162,155,254,0.5)' : '1px solid rgba(255,255,255,0.12)';
        b.style.background = active ? 'rgba(162,155,254,0.15)' : 'rgba(255,255,255,0.04)';
        b.style.color = active ? '#a29bfe' : 'var(--text-muted)';
        b.style.fontWeight = active ? '600' : '400';
    });
    renderAssetsLibrary();
}

async function loadAssetsLibraryView() {
    const container = document.getElementById('assetsLibraryContainer');
    if (container) container.innerHTML = '<div class="glass" style="padding:18px;border-radius:14px;font-size:13px;color:var(--text-muted);">Loading assets library...</div>';
    try {
        const res = await fetch(`${API_BASE}/assets/library`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        _assetsLibraryData = await res.json();
        renderAssetsLibrary();
    } catch (err) {
        if (container) container.innerHTML = `<div class="glass" style="padding:18px;border-radius:14px;color:#ff7675;">❌ Failed to load assets: ${escapeHtml(err.message)}</div>`;
    }
}

function _assetChipHtml(label, url, typeHint) {
    const safeUrl = escapeHtml(url);
    const safeLabel = escapeHtml(label);
    if (typeHint === 'image') {
        return `<a href="${safeUrl}" target="_blank" style="display:flex;flex-direction:column;gap:4px;width:110px;text-decoration:none;color:#e2e8f0;font-size:11px;background:rgba(255,255,255,0.04);padding:6px;border-radius:8px;border:1px solid rgba(255,255,255,0.08);">
            <img src="${safeUrl}" loading="lazy" style="width:100%;height:78px;object-fit:cover;border-radius:6px;background:#111;">
            <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${safeLabel}</span>
        </a>`;
    }
    if (typeHint === 'audio') {
        return `<div style="display:flex;flex-direction:column;gap:4px;padding:8px;border-radius:8px;background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.08);min-width:210px;">
            <span style="font-size:11px;color:#a29bfe;">${safeLabel}</span>
            <audio controls src="${safeUrl}" style="height:28px;width:100%;"></audio>
        </div>`;
    }
    return `<a href="${safeUrl}" target="_blank" style="display:inline-flex;align-items:center;gap:6px;padding:6px 10px;border-radius:8px;background:rgba(0,184,148,0.14);border:1px solid rgba(0,184,148,0.35);color:#55efc4;font-size:11px;text-decoration:none;">
        <i class="ri-video-line"></i> ${safeLabel}
    </a>`;
}

function renderAssetsLibrary() {
    const container = document.getElementById('assetsLibraryContainer');
    if (!container || !_assetsLibraryData) return;
    const q = (document.getElementById('assetsSearch')?.value || '').trim().toLowerCase();
    const scope = _assetsLibraryScope;
    const sections = [];

    if (scope === 'all' || scope === 'series') {
        const seriesList = (_assetsLibraryData.series || []).filter(s =>
            !q || (s.title || '').toLowerCase().includes(q) || (s.episodes || []).some(e => (e.title || '').toLowerCase().includes(q))
        );
        seriesList.forEach(s => {
            const bibleHtml = (s.bible_sheets || []).map(b => _assetChipHtml(`${b.group}: ${b.name}`, b.url, 'image')).join('');
            const epsHtml = (s.episodes || []).map(ep => {
                const media = [
                    ...(ep.final_video_url ? [_assetChipHtml('Final Episode MP4', ep.final_video_url, 'video')] : []),
                    ...(ep.sheets || []).map(sh => _assetChipHtml(`${sh.group}: ${sh.name}`, sh.url, 'image')),
                    ...(ep.scene_assets || []).map(sa => _assetChipHtml(`Sc ${sa.scene_number} ${sa.type}`, sa.url, sa.type)),
                ].join('');
                return `<details open style="padding:10px 12px;border-radius:10px;background:rgba(255,255,255,0.03);border:1px solid rgba(255,255,255,0.08);margin-top:8px;">
                    <summary style="cursor:pointer;font-size:13px;font-weight:600;color:#e2e8f0;">
                        S${ep.season_number}E${ep.episode_number}: ${escapeHtml(ep.title)} <span style="font-weight:400;color:var(--text-muted);">(${escapeHtml(ep.status)})</span>
                    </summary>
                    <div style="display:flex;flex-wrap:wrap;gap:8px;margin-top:10px;">${media || '<span style="font-size:12px;color:var(--text-muted);">No assets yet.</span>'}</div>
                </details>`;
            }).join('');
            sections.push(`<div class="glass" style="padding:16px;border-radius:14px;">
                <h3 style="margin:0 0 8px 0;font-size:15px;color:#a29bfe;"><i class="ri-film-line"></i> Series: ${escapeHtml(s.title)}</h3>
                ${bibleHtml ? `<div style="display:flex;flex-wrap:wrap;gap:8px;margin-bottom:10px;">${bibleHtml}</div>` : ''}
                ${epsHtml || '<div style="font-size:12px;color:var(--text-muted);">No episodes yet.</div>'}
            </div>`);
        });
    }

    if (scope === 'all' || scope === 'channels') {
        const chList = (_assetsLibraryData.channels || []).filter(ch =>
            !q || (ch.channel_name || '').toLowerCase().includes(q) || (ch.items || []).some(it => (it.title || '').toLowerCase().includes(q))
        );
        chList.forEach(ch => {
            const itemsHtml = (ch.items || []).map(it => {
                const chips = (it.assets || []).map(a => {
                    const kind = a.asset_type.includes('image') || a.asset_type.includes('thumb') ? 'image' : (a.asset_type.includes('audio') ? 'audio' : 'video');
                    return _assetChipHtml(`${a.asset_type}: ${a.filename}`, a.url, kind);
                }).join('');
                return `<details style="padding:10px 12px;border-radius:10px;background:rgba(255,255,255,0.03);border:1px solid rgba(255,255,255,0.08);margin-top:8px;">
                    <summary style="cursor:pointer;font-size:13px;font-weight:600;color:#e2e8f0;">
                        ${escapeHtml(it.title)} <span style="font-weight:400;color:var(--text-muted);">(${escapeHtml(it.status)} · ${(it.assets || []).length} assets)</span>
                    </summary>
                    <div style="display:flex;flex-wrap:wrap;gap:8px;margin-top:10px;">${chips || '<span style="font-size:12px;color:var(--text-muted);">No assets recorded.</span>'}</div>
                </details>`;
            }).join('');
            sections.push(`<div class="glass" style="padding:16px;border-radius:14px;">
                <h3 style="margin:0 0 8px 0;font-size:15px;color:#74b9ff;"><i class="ri-tv-2-line"></i> Channel: ${escapeHtml(ch.channel_name)}</h3>
                ${itemsHtml}
            </div>`);
        });
    }

    if (scope === 'all' || scope === 'longform') {
        const lfList = (_assetsLibraryData.longform || []).filter(p =>
            !q || (p.title || '').toLowerCase().includes(q) || (p.project_id || '').toLowerCase().includes(q)
        );
        lfList.forEach(p => {
            const media = [
                ...(p.final_video_url ? [_assetChipHtml('Final Long-Form MP4', p.final_video_url, 'video')] : []),
                ...(p.thumbnail_url ? [_assetChipHtml('Thumbnail', p.thumbnail_url, 'image')] : []),
                ...(p.mixed_audio_url ? [_assetChipHtml('Mixed Audio', p.mixed_audio_url, 'audio')] : []),
                ...(p.references || []).map(r => _assetChipHtml(`${r.type}: ${r.name}`, r.url, 'image')),
                ...(p.shots || []).flatMap(sh => [
                    ...(sh.keyframe_url ? [_assetChipHtml(`${sh.shot_id} keyframe`, sh.keyframe_url, 'image')] : []),
                    ...(sh.video_url ? [_assetChipHtml(`${sh.shot_id} clip`, sh.video_url, 'video')] : []),
                ]),
            ].join('');
            sections.push(`<div class="glass" style="padding:16px;border-radius:14px;">
                <h3 style="margin:0 0 8px 0;font-size:15px;color:#55efc4;"><i class="ri-clapperboard-line"></i> Long-Form: ${escapeHtml(p.title)} <span style="font-size:12px;font-weight:400;color:var(--text-muted);">(${escapeHtml(p.status)})</span></h3>
                <div style="display:flex;flex-wrap:wrap;gap:8px;">${media || '<span style="font-size:12px;color:var(--text-muted);">No assets rendered yet.</span>'}</div>
            </div>`);
        });
    }

    container.innerHTML = sections.length
        ? sections.join('')
        : '<div class="glass" style="padding:24px;border-radius:14px;text-align:center;color:var(--text-muted);font-size:13px;">No matching assets found.</div>';
}

// ======================== SCENE EDITOR & SELECTIVE MERGE ========================
let _sceneEditorContentId = '';
let _sceneEditorData = null;

async function loadSceneEditorView(preselectId = '') {
    const listEl = document.getElementById('sceneEditorContentList');
    if (!listEl) return;
    listEl.innerHTML = '<div style="font-size:12px;color:var(--text-muted);">Loading videos...</div>';
    try {
        const res = await fetch(`${API_BASE}/content/?limit=60`);
        const items = res.ok ? await res.json() : [];
        if (!Array.isArray(items) || !items.length) {
            listEl.innerHTML = '<div style="font-size:12px;color:var(--text-muted);">No videos found.</div>';
            return;
        }
        listEl.innerHTML = items.map(it => {
            const active = (preselectId || _sceneEditorContentId) === it.id;
            return `<button type="button" onclick="selectSceneEditorContent('${escapeHtml(it.id)}')"
                style="text-align:left;padding:9px 11px;border-radius:10px;border:1px solid ${active ? 'rgba(162,155,254,0.6)' : 'rgba(255,255,255,0.08)'};background:${active ? 'rgba(162,155,254,0.16)' : 'rgba(255,255,255,0.04)'};color:#e2e8f0;font-size:12px;cursor:pointer;">
                <div style="font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(it.title || 'Untitled')}</div>
                <div style="font-size:11px;color:var(--text-muted);">${escapeHtml(it.status || '')}</div>
            </button>`;
        }).join('');
        const targetId = preselectId || _sceneEditorContentId || items[0].id;
        if (targetId) await selectSceneEditorContent(targetId);
    } catch (err) {
        listEl.innerHTML = `<div style="font-size:12px;color:#ff7675;">Failed to load: ${escapeHtml(err.message)}</div>`;
    }
}

async function selectSceneEditorContent(contentId) {
    _sceneEditorContentId = contentId;
    const statusEl = document.getElementById('sceneEditorStatus');
    const titleEl = document.getElementById('sceneEditorTitle');
    const gridEl = document.getElementById('sceneEditorGrid');
    const regenBtn = document.getElementById('sceneEditorRegenBtn');
    const mergeBtn = document.getElementById('sceneEditorMergeBtn');
    if (statusEl) statusEl.textContent = 'Loading scene breakdown...';
    try {
        const res = await fetch(`${API_BASE}/content/${encodeURIComponent(contentId)}/scenes/breakdown`);
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
        _sceneEditorData = data;
        if (titleEl) titleEl.textContent = data.title || 'Scene Breakdown';
        if (statusEl) statusEl.textContent = `${(data.scenes || []).length} scenes · Status: ${data.status}`;
        if (regenBtn) regenBtn.disabled = !(data.scenes || []).length;
        if (mergeBtn) mergeBtn.disabled = (data.scenes || []).length < 2;

        if (gridEl) {
            gridEl.innerHTML = (data.scenes || []).map(sc => {
                const mediaHtml = sc.video_url
                    ? `<video controls src="${escapeHtml(sc.video_url)}" style="width:100%;max-height:220px;border-radius:10px;background:#000;"></video>`
                    : (sc.image_url ? `<img src="${escapeHtml(sc.image_url)}" style="width:100%;max-height:220px;object-fit:cover;border-radius:10px;">` : '<div style="padding:28px;text-align:center;border-radius:10px;background:rgba(255,255,255,0.03);color:var(--text-muted);font-size:12px;">No clip rendered yet</div>');
                return `<div class="glass" style="padding:14px;border-radius:14px;display:flex;flex-direction:column;gap:10px;">
                    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
                        <label style="display:flex;align-items:center;gap:8px;font-size:13px;font-weight:600;color:#a29bfe;cursor:pointer;">
                            <input type="checkbox" class="scene-editor-chk" data-scene="${sc.scene_number}" style="accent-color:#a29bfe;">
                            Scene ${sc.scene_number} ${sc.narrative_beat ? `(${escapeHtml(sc.narrative_beat)})` : ''}
                        </label>
                        <span style="font-size:11px;color:var(--text-muted);">${sc.duration || 5}s</span>
                    </div>
                    ${mediaHtml}
                    <div>
                        <label style="display:block;font-size:11px;color:var(--text-muted);margin-bottom:4px;">Visual Prompt (editable)</label>
                        <textarea id="scenePrompt_${sc.scene_number}" rows="3" style="width:100%;padding:8px 10px;background:rgba(255,255,255,0.06);border:1px solid rgba(255,255,255,0.12);border-radius:8px;color:#fff;font-size:12px;">${escapeHtml(sc.visual_prompt || '')}</textarea>
                    </div>
                    ${sc.narration ? `<div style="font-size:11px;color:#dfe6e9;background:rgba(255,255,255,0.03);padding:6px 8px;border-radius:6px;"><strong>Narration:</strong> ${escapeHtml(sc.narration)}</div>` : ''}
                    <div style="display:flex;gap:8px;flex-wrap:wrap;">
                        <button type="button" onclick="saveScenePromptOnly(${sc.scene_number})" class="btn-sm" style="padding:5px 10px;border-radius:8px;border:1px solid rgba(255,255,255,0.14);background:rgba(255,255,255,0.06);color:#fff;font-size:11px;cursor:pointer;">Save Prompt</button>
                        <button type="button" onclick="regenerateSingleEditorScene(${sc.scene_number})" class="btn-sm" style="padding:5px 10px;border-radius:8px;border:1px solid rgba(162,155,254,0.45);background:rgba(162,155,254,0.16);color:#a29bfe;font-size:11px;cursor:pointer;">Regenerate Scene</button>
                    </div>
                </div>`;
            }).join('');
        }
    } catch (err) {
        if (statusEl) statusEl.textContent = `❌ ${err.message}`;
    }
}

async function saveScenePromptOnly(sceneNumber) {
    if (!_sceneEditorContentId) return;
    const statusEl = document.getElementById('sceneEditorStatus');
    const promptVal = (document.getElementById(`scenePrompt_${sceneNumber}`)?.value || '').trim();
    if (!promptVal) return;
    const res = await fetch(`${API_BASE}/content/${encodeURIComponent(_sceneEditorContentId)}/scenes/${sceneNumber}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ visual_prompt: promptVal }),
    });
    if (res.ok && statusEl) statusEl.textContent = `✅ Saved prompt for Scene ${sceneNumber}.`;
}

async function regenerateSingleEditorScene(sceneNumber) {
    await _runSceneRegeneration([sceneNumber]);
}

async function regenerateSelectedScenes() {
    const checked = Array.from(document.querySelectorAll('.scene-editor-chk:checked')).map(el => Number(el.dataset.scene));
    if (!checked.length) {
        const statusEl = document.getElementById('sceneEditorStatus');
        if (statusEl) statusEl.textContent = '❌ Check at least one scene to regenerate.';
        return;
    }
    await _runSceneRegeneration(checked);
}

async function _runSceneRegeneration(sceneNumbers) {
    if (!_sceneEditorContentId || !sceneNumbers.length) return;
    const statusEl = document.getElementById('sceneEditorStatus');
    const overrides = {};
    sceneNumbers.forEach(num => {
        const val = (document.getElementById(`scenePrompt_${num}`)?.value || '').trim();
        if (val) overrides[num] = val;
    });
    if (statusEl) statusEl.textContent = `Queueing regeneration for scene(s) ${sceneNumbers.join(', ')}...`;
    try {
        const res = await fetch(`${API_BASE}/content/${encodeURIComponent(_sceneEditorContentId)}/regenerate`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                mode: 'scene',
                scene_numbers: sceneNumbers,
                prompt_overrides: overrides,
                reason: 'Edited scene prompt in Scene Editor',
            }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
        if (statusEl) statusEl.textContent = `✅ Queued job ${data.job_id} for scene(s) ${sceneNumbers.join(', ')}.`;
    } catch (err) {
        if (statusEl) statusEl.textContent = `❌ Regeneration failed: ${err.message}`;
    }
}

async function mergeEditorScenes() {
    if (!_sceneEditorContentId) return;
    const statusEl = document.getElementById('sceneEditorStatus');
    const checked = Array.from(document.querySelectorAll('.scene-editor-chk:checked')).map(el => Number(el.dataset.scene));
    if (statusEl) statusEl.textContent = checked.length ? `Merging selected scenes (${checked.join(', ')})...` : 'Merging all rendered scenes...';
    try {
        const res = await fetch(`${API_BASE}/content/${encodeURIComponent(_sceneEditorContentId)}/scenes/merge`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ scene_numbers: checked.length ? checked : null }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
        const box = document.getElementById('sceneEditorMergeBox');
        const vid = document.getElementById('sceneEditorMergeVideo');
        const dl = document.getElementById('sceneEditorMergeDl');
        if (vid) vid.src = data.url;
        if (dl) {
            dl.href = data.url;
            dl.setAttribute('download', data.filename || 'merged_scenes.mp4');
        }
        if (box) box.style.display = 'block';
        if (statusEl) statusEl.textContent = `✅ Merged ${data.merged_scene_count} scenes (${data.duration}s).`;
    } catch (err) {
        if (statusEl) statusEl.textContent = `❌ Merge failed: ${err.message}`;
    }
}
