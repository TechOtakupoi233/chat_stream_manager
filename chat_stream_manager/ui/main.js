(() => {
  "use strict";

  const host = document.querySelector(".html-sandbox-host");
  const root = host && host.shadowRoot ? host.shadowRoot : document;
  const app = root.querySelector("#stream-manager-app");
  if (!app) return;

  // 幂等清理：脚本重载前释放上一实例的定时器与事件监听
  if (typeof window.__scDispose === "function") {
    try {
      window.__scDispose();
    } catch (_err) {
      /* 忽略旧实例清理异常 */
    }
  }

  const API_BASE = "/webui/api/stream-manager";
  const timers = new Set();
  const disposers = [];

  function later(fn, ms) {
    const id = window.setTimeout(() => {
      timers.delete(id);
      fn();
    }, ms);
    timers.add(id);
    return id;
  }

  function cancelTimer(id) {
    if (id !== null && id !== undefined) {
      window.clearTimeout(id);
      timers.delete(id);
    }
  }

  function on(element, type, handler, options) {
    if (!element) return;
    element.addEventListener(type, handler, options);
    disposers.push(() => element.removeEventListener(type, handler, options));
  }

  window.__scDispose = () => {
    for (const id of Array.from(timers)) {
      window.clearTimeout(id);
    }
    timers.clear();
    while (disposers.length) {
      const dispose = disposers.pop();
      try {
        dispose();
      } catch (_err) {
        /* 忽略清理异常 */
      }
    }
  };

  // HtmlSandbox 会注入 const sys，不能重复声明
  function getSys() {
    try {
      if (typeof sys !== "undefined" && sys) return sys;
    } catch (_err) {
      /* sys 未注入 */
    }
    const keys = ["__plugin_sys_stream_manager", "__plugin_sys"];
    for (const key of keys) {
      if (window[key]) return window[key];
    }
    return null;
  }

  function readAuthToken() {
    // WebUI 登录后会把口令令牌写入 sessionStorage（key: neo_token），
    // 与全局 X-API-Key / Bearer 校验保持一致。
    try {
      const token = window.sessionStorage ? window.sessionStorage.getItem("neo_token") : null;
      return token || null;
    } catch (_err) {
      return null;
    }
  }

  async function request(path, options = {}) {
    // 注意：不走 sys.request。它基于 WebUI 的 axios 实例，请求拦截器会写入
    // X-API-Key / Authorization；同时 HtmlSandbox 对 XMLHttpRequest.send 的补丁
    // 会再次写入同名请求头。XMLHttpRequest.setRequestHeader 对同名头是追加语义，
    // 服务端最终收到 "public1d, public1d" 这类拼接值，VerifiedDep 校验失败返回 403。
    // 直接使用 fetch：HtmlSandbox 的 fetch 补丁通过 Headers.set 写入（覆盖而非追加），
    // 不会产生重复头；这里显式携带令牌，兼容未打补丁的环境。
    const requestOptions = {
      method: options.method || "GET",
      headers: Object.assign({}, options.headers || {}),
    };
    const token = readAuthToken();
    if (token) {
      requestOptions.headers["X-API-Key"] = token;
    }
    if (options.body !== undefined) {
      requestOptions.headers["Content-Type"] = "application/json";
      requestOptions.body = JSON.stringify(options.body);
    }
    const response = await fetch(API_BASE + path, requestOptions);
    let payload = null;
    try {
      payload = await response.json();
    } catch (_err) {
      payload = null;
    }
    if (!response.ok || !payload || payload.code !== 200) {
      const message = (payload && payload.message) || `请求失败（HTTP ${response.status}）`;
      const error = new Error(message);
      error.status = response.status;
      throw error;
    }
    return payload.data;
  }

  const ESCAPE_MAP = {
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  };

  function esc(value) {
    if (value === null || value === undefined) return "";
    return String(value).replace(/[&<>"']/g, (ch) => ESCAPE_MAP[ch]);
  }

  function formatNumber(value) {
    const num = Number(value || 0);
    const sysObj = getSys();
    if (sysObj && sysObj.format && typeof sysObj.format.number === "function") {
      try {
        return sysObj.format.number(num);
      } catch (_err) {
        /* 回退到本地格式化 */
      }
    }
    try {
      return num.toLocaleString("zh-CN");
    } catch (_err) {
      return String(num);
    }
  }

  function formatTime(item) {
    const ts = item.last_active_time_ts;
    if (typeof ts === "number" && Number.isFinite(ts) && ts > 0) {
      try {
        const date = new Date(ts * 1000);
        const pad = (n) => String(n).padStart(2, "0");
        return (
          `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ` +
          `${pad(date.getHours())}:${pad(date.getMinutes())}`
        );
      } catch (_err) {
        /* 回退到原始字符串 */
      }
    }
    return item.last_active_time || "—";
  }

  function chatTypeLabel(chatType) {
    if (chatType === "group") return "群聊";
    if (chatType === "private") return "私聊";
    return chatType || "未知类型";
  }

  const el = {
    refresh: app.querySelector("#sc-refresh"),
    editToggle: app.querySelector("#sc-edit-toggle"),
    editToggleIcon: app.querySelector("#sc-edit-toggle-icon"),
    editToggleLabel: app.querySelector("#sc-edit-toggle-label"),
    searchInput: app.querySelector("#sc-search-input"),
    platformFilter: app.querySelector("#sc-platform-filter"),
    chatTypeFilter: app.querySelector("#sc-chat-type-filter"),
    resultBanner: app.querySelector("#sc-result-banner"),
    resultBannerBody: app.querySelector("#sc-result-banner-body"),
    bannerClose: app.querySelector("#sc-banner-close"),
    editBar: app.querySelector("#sc-edit-bar"),
    selectAll: app.querySelector("#sc-select-all"),
    selectAllLabel: app.querySelector("#sc-select-all-label"),
    selectionStats: app.querySelector("#sc-selection-stats"),
    clearSelection: app.querySelector("#sc-clear-selection"),
    deleteSelected: app.querySelector("#sc-delete-selected"),
    deleteSelectedLabel: app.querySelector("#sc-delete-selected-label"),
    loading: app.querySelector("#sc-loading"),
    empty: app.querySelector("#sc-empty"),
    emptyTitle: app.querySelector("#sc-empty-title"),
    emptyHint: app.querySelector("#sc-empty-hint"),
    list: app.querySelector("#sc-list"),
    footerCount: app.querySelector("#sc-footer-count"),
    modal: app.querySelector("#sc-modal"),
    modalBody: app.querySelector("#sc-modal-body"),
    modalClose: app.querySelector("#sc-modal-close"),
    modalCancel: app.querySelector("#sc-modal-cancel"),
    modalConfirm: app.querySelector("#sc-modal-confirm"),
    modalConfirmLabel: app.querySelector("#sc-modal-confirm-label"),
    previewLoading: app.querySelector("#sc-preview-loading"),
    previewContent: app.querySelector("#sc-preview-content"),
    previewTotals: app.querySelector("#sc-preview-totals"),
    previewList: app.querySelector("#sc-preview-list"),
    previewExpand: app.querySelector("#sc-preview-expand"),
    processingBox: app.querySelector("#sc-processing-box"),
    processingTitle: app.querySelector("#sc-processing-title"),
    processingDetail: app.querySelector("#sc-processing-detail"),
    forceCheckbox: app.querySelector("#sc-force-checkbox"),
    modalError: app.querySelector("#sc-modal-error"),
    toast: app.querySelector("#sc-toast"),
  };

  const state = {
    items: [],
    platforms: [],
    chatTypes: [],
    editMode: false,
    selected: new Set(),
    loading: false,
    filters: { platform: "", chatType: "", keyword: "" },
    banner: null,
    modal: {
      open: false,
      loading: false,
      preview: null,
      ids: [],
      force: false,
      submitting: false,
      expanded: false,
      error: "",
    },
  };

  let pendingReload = false;
  let searchTimer = null;
  let toastTimer = null;

  function toast(message, level = "info") {
    const sysObj = getSys();
    if (sysObj && sysObj.ui && typeof sysObj.ui.toast === "function") {
      try {
        sysObj.ui.toast(message, level);
        return;
      } catch (_err) {
        /* 回退到页内轻提示 */
      }
    }
    if (!el.toast) return;
    el.toast.textContent = message;
    el.toast.hidden = false;
    cancelTimer(toastTimer);
    toastTimer = later(() => {
      if (el.toast) el.toast.hidden = true;
      toastTimer = null;
    }, 3200);
  }

  function pruneSelection() {
    const visibleIds = new Set(state.items.map((item) => item.stream_id));
    for (const id of Array.from(state.selected)) {
      if (!visibleIds.has(id)) state.selected.delete(id);
    }
  }

  function showLoading(isLoading) {
    if (el.loading) el.loading.hidden = !isLoading;
  }

  async function loadStreams() {
    if (state.loading) {
      pendingReload = true;
      return;
    }
    state.loading = true;
    showLoading(true);
    try {
      const params = new URLSearchParams();
      if (state.filters.platform) params.set("platform", state.filters.platform);
      if (state.filters.chatType) params.set("chat_type", state.filters.chatType);
      if (state.filters.keyword) params.set("keyword", state.filters.keyword);
      const query = params.toString();
      const data = await request(`/streams${query ? `?${query}` : ""}`);
      state.items = Array.isArray(data && data.items) ? data.items : [];
      state.platforms = Array.isArray(data && data.platforms) ? data.platforms : [];
      state.chatTypes = Array.isArray(data && data.chat_types) ? data.chat_types : [];
      pruneSelection();
    } catch (err) {
      toast((err && err.message) || "加载消息流失败", "error");
    } finally {
      state.loading = false;
      showLoading(false);
      render();
      if (pendingReload) {
        pendingReload = false;
        loadStreams();
      }
    }
  }

  function setSelectOptions(select, values, allLabel, labelFn) {
    if (!select) return;
    const signature = values.join("|");
    if (select.dataset.scSig !== signature) {
      const options = [`<option value="">${esc(allLabel)}</option>`].concat(
        values.map((value) => `<option value="${esc(value)}">${esc(labelFn(value))}</option>`)
      );
      select.innerHTML = options.join("");
      select.dataset.scSig = signature;
    }
  }

  function renderSelectors() {
    if (el.platformFilter) {
      setSelectOptions(el.platformFilter, state.platforms, "全部平台", (value) => value);
      el.platformFilter.value = state.platforms.includes(state.filters.platform)
        ? state.filters.platform
        : "";
    }
    if (el.chatTypeFilter) {
      const types = Array.from(new Set(["private", "group"].concat(state.chatTypes)));
      setSelectOptions(el.chatTypeFilter, types, "全部类型", chatTypeLabel);
      el.chatTypeFilter.value = types.includes(state.filters.chatType)
        ? state.filters.chatType
        : "";
    }
  }

  function renderHeaderButton() {
    if (el.editToggleLabel) {
      el.editToggleLabel.textContent = state.editMode ? "完成" : "编辑";
    }
    if (el.editToggleIcon) {
      el.editToggleIcon.textContent = state.editMode ? "done" : "edit";
    }
  }

  function renderEditBar() {
    if (!el.editBar) return;
    el.editBar.hidden = !state.editMode;
    const visibleCount = state.items.length;
    const selectedCount = state.selected.size;
    const visibleSelectedCount = state.items.filter((item) =>
      state.selected.has(item.stream_id)
    ).length;
    const allSelected = visibleCount > 0 && visibleSelectedCount === visibleCount;
    const someSelected = visibleSelectedCount > 0 && !allSelected;

    if (el.selectAll) {
      el.selectAll.checked = allSelected;
      el.selectAll.indeterminate = someSelected;
      el.selectAll.disabled = visibleCount === 0;
    }
    if (el.selectAllLabel) {
      el.selectAllLabel.textContent = allSelected
        ? "取消全选"
        : `全选当前 (${visibleCount})`;
    }
    if (el.selectionStats) {
      el.selectionStats.textContent = `已选 ${selectedCount} / 当前可见 ${visibleCount}`;
    }
    if (el.clearSelection) {
      el.clearSelection.disabled = selectedCount === 0;
    }
    if (el.deleteSelected) {
      el.deleteSelected.disabled = selectedCount === 0;
    }
    if (el.deleteSelectedLabel) {
      el.deleteSelectedLabel.textContent = `删除所选 (${selectedCount})`;
    }
  }

  function rowHtml(item) {
    const streamId = esc(item.stream_id);
    const isSelected = state.selected.has(item.stream_id);
    const checkbox = state.editMode
      ? `<label class="sc-row-check"><input type="checkbox" data-row-check="${streamId}" ${
          isSelected ? "checked" : ""
        } aria-label="选择聊天流 ${esc(item.display_name)}" /></label>`
      : "";
    const badges = [];
    if (item.platform) {
      badges.push(`<span class="sc-badge sc-badge-platform">${esc(item.platform)}</span>`);
    }
    badges.push(`<span class="sc-badge">${esc(chatTypeLabel(item.chat_type))}</span>`);
    if (item.is_processing) {
      badges.push(
        '<span class="sc-badge sc-badge-processing"><span class="material-symbols-rounded" aria-hidden="true">progress_activity</span>处理中</span>'
      );
    }
    if (Number(item.unread_count) > 0) {
      badges.push(
        `<span class="sc-badge sc-badge-unread">未读 ${esc(formatNumber(item.unread_count))}</span>`
      );
    }
    return `<div class="sc-row ${
      state.editMode ? "sc-selectable" : "sc-row-browse"
    } ${isSelected ? "sc-selected" : ""}" role="listitem" data-row-id="${streamId}">
      ${checkbox}
      <div class="sc-row-main">
        <div class="sc-row-top">
          <span class="sc-row-name" title="${esc(item.display_name)}">${esc(item.display_name)}</span>
          ${badges.join("")}
        </div>
        <div class="sc-row-sub">
          <span class="sc-stream-id" title="${streamId}">${streamId}</span>
          <button type="button" class="sc-copy-btn" data-copy="${streamId}" title="复制 stream_id" aria-label="复制 stream_id">
            <span class="material-symbols-rounded" aria-hidden="true">content_copy</span>
          </button>
        </div>
      </div>
      <div class="sc-row-meta">
        <span class="sc-meta-item" title="消息条数">
          <span class="material-symbols-rounded" aria-hidden="true">chat_bubble</span>
          <span class="sc-meta-strong">${esc(formatNumber(item.message_count))}</span> 条消息
        </span>
        <span class="sc-meta-item" title="动作记录条数">
          <span class="material-symbols-rounded" aria-hidden="true">history</span>
          <span class="sc-meta-strong">${esc(formatNumber(item.action_record_count))}</span> 条动作
        </span>
        <span class="sc-meta-item" title="最后活跃时间">
          <span class="material-symbols-rounded" aria-hidden="true">schedule</span>
          ${esc(formatTime(item))}
        </span>
      </div>
    </div>`;
  }

  function renderList() {
    if (!el.list) return;
    const hasFilters = Boolean(
      state.filters.platform || state.filters.chatType || state.filters.keyword
    );
    if (!state.items.length) {
      el.list.innerHTML = "";
      if (el.empty) {
        el.empty.hidden = false;
        if (el.emptyTitle) el.emptyTitle.textContent = hasFilters ? "没有匹配的消息流" : "暂无消息流";
        if (el.emptyHint) {
          el.emptyHint.textContent = hasFilters
            ? "尝试调整筛选条件或清空搜索关键词"
            : "当前还没有任何聊天流记录";
        }
      }
    } else {
      if (el.empty) el.empty.hidden = true;
      el.list.innerHTML = state.items.map(rowHtml).join("");
    }
    if (el.footerCount) {
      el.footerCount.textContent = `共 ${state.items.length} 条消息流`;
    }
  }

  function renderBanner() {
    if (!el.resultBanner || !el.resultBannerBody) return;
    if (!state.banner) {
      el.resultBanner.hidden = true;
      el.resultBannerBody.innerHTML = "";
      return;
    }
    const { summary, skipped, failed } = state.banner;
    const parts = [
      `<strong>删除完成：已删除 ${esc(summary.deleted_count || 0)} 个，跳过 ${esc(
        summary.skipped_count || 0
      )} 个，失败 ${esc(summary.failed_count || 0)} 个</strong>`,
      `<div>共清理 ${esc(formatNumber(summary.total_deleted_messages || 0))} 条消息、${esc(
        formatNumber(summary.total_deleted_action_records || 0)
      )} 条动作记录</div>`,
    ];
    const reasonLabel = (reason) => {
      if (reason === "not_found") return "流不存在";
      if (reason === "chatter_processing") return "正在处理中";
      return reason || "未知原因";
    };
    if (skipped && skipped.length) {
      const listItems = skipped
        .map((item) => `<li>${esc(item.stream_id)} — ${esc(reasonLabel(item.reason))}</li>`)
        .join("");
      parts.push(`<div>被跳过：</div><ul>${listItems}</ul>`);
    }
    if (failed && failed.length) {
      const listItems = failed
        .map((item) => `<li>${esc(item.stream_id)} — ${esc(item.error || "删除失败")}</li>`)
        .join("");
      parts.push(`<div>删除失败：</div><ul>${listItems}</ul>`);
    }
    el.resultBannerBody.innerHTML = parts.join("");
    el.resultBanner.hidden = false;
  }

  function render() {
    renderSelectors();
    renderHeaderButton();
    renderEditBar();
    renderList();
    renderBanner();
  }

  function renderModal() {
    if (!el.modal) return;
    const modal = state.modal;
    el.modal.hidden = !modal.open;
    if (!modal.open) return;

    if (el.previewLoading) el.previewLoading.hidden = !modal.loading;
    if (el.previewContent) el.previewContent.hidden = !(modal.preview && !modal.loading);
    if (el.modalError) {
      el.modalError.hidden = !modal.error;
      el.modalError.textContent = modal.error || "";
    }
    if (el.modalConfirm) {
      el.modalConfirm.disabled = Boolean(modal.loading || modal.submitting || !modal.preview);
    }
    if (el.modalConfirmLabel) {
      el.modalConfirmLabel.textContent = modal.submitting ? "正在删除…" : "确认彻底删除";
    }
    if (el.modalCancel) el.modalCancel.disabled = modal.submitting;
    if (el.modalClose) el.modalClose.disabled = modal.submitting;

    const preview = modal.preview;
    if (!preview) return;

    if (el.previewTotals) {
      el.previewTotals.innerHTML = [
        `<span class="sc-total-chip"><strong>${esc(preview.total_streams || 0)}</strong> 个聊天流</span>`,
        `<span class="sc-total-chip"><strong>${esc(
          formatNumber(preview.total_messages || 0)
        )}</strong> 条消息</span>`,
        `<span class="sc-total-chip"><strong>${esc(
          formatNumber(preview.total_action_records || 0)
        )}</strong> 条动作记录</span>`,
      ].join("");
    }

    const streams = Array.isArray(preview.streams) ? preview.streams : [];
    if (el.previewList) {
      const limit = modal.expanded ? streams.length : 6;
      el.previewList.innerHTML = streams
        .slice(0, limit)
        .map((item) => {
          if (!item.exists) {
            return `<div class="sc-preview-item">
              <span class="sc-preview-item-name">${esc(item.display_name || item.stream_id)}</span>
              <span class="sc-preview-item-meta">流不存在，将跳过</span>
            </div>`;
          }
          const metaParts = [
            `${formatNumber(item.message_count || 0)} 消息`,
            `${formatNumber(item.action_record_count || 0)} 动作`,
          ];
          if (item.is_processing) metaParts.push("处理中");
          return `<div class="sc-preview-item">
            <span class="sc-preview-item-name" title="${esc(item.stream_id)}">${esc(
              item.display_name || item.stream_id
            )} <span class="sc-badge">${esc(chatTypeLabel(item.chat_type))}</span></span>
            <span class="sc-preview-item-meta">${esc(metaParts.join(" · "))}</span>
          </div>`;
        })
        .join("");
    }
    if (el.previewExpand) {
      if (streams.length > 6) {
        el.previewExpand.hidden = false;
        el.previewExpand.textContent = modal.expanded
          ? `收起（共 ${streams.length} 条）`
          : `展开查看全部（共 ${streams.length} 条）`;
      } else {
        el.previewExpand.hidden = true;
      }
    }

    const processingIds = Array.isArray(preview.processing_stream_ids)
      ? preview.processing_stream_ids
      : [];
    if (el.processingBox) {
      el.processingBox.hidden = processingIds.length === 0;
      if (processingIds.length) {
        if (el.processingTitle) {
          el.processingTitle.textContent = `有 ${processingIds.length} 个流正在处理中`;
        }
        if (el.processingDetail) {
          el.processingDetail.textContent = `默认将跳过：${processingIds.join("、")}`;
        }
        if (el.forceCheckbox) {
          el.forceCheckbox.checked = Boolean(modal.force);
          el.forceCheckbox.disabled = Boolean(modal.submitting);
        }
      }
    }
  }

  function openModal(ids) {
    state.modal = {
      open: true,
      loading: true,
      preview: null,
      ids,
      force: false,
      submitting: false,
      expanded: false,
      error: "",
    };
    renderModal();
    // HtmlSandbox 的 :host 带 contain: layout，position: fixed 以内容为包含块；
    // 列表较长时弹窗可能落在视口之外，打开后主动滚入视口居中。
    if (el.modal) {
      const dialog = el.modal.querySelector(".sc-modal");
      if (dialog && typeof dialog.scrollIntoView === "function") {
        dialog.scrollIntoView({ block: "center", behavior: "smooth" });
      }
    }
  }

  function closeModal() {
    if (state.modal.submitting) return;
    state.modal.open = false;
    state.modal.preview = null;
    state.modal.error = "";
    renderModal();
  }

  async function openPreview() {
    const ids = Array.from(state.selected);
    if (!ids.length) return;
    openModal(ids);
    try {
      const data = await request("/preview", { method: "POST", body: { stream_ids: ids } });
      if (!state.modal.open) return;
      state.modal.preview = data;
      state.modal.loading = false;
      renderModal();
    } catch (err) {
      if (!state.modal.open) return;
      state.modal.loading = false;
      state.modal.error = (err && err.message) || "统计删除影响失败";
      renderModal();
    }
  }

  async function confirmDelete() {
    const modal = state.modal;
    if (modal.submitting || modal.loading || !modal.preview) return;
    modal.submitting = true;
    modal.error = "";
    renderModal();
    try {
      const result = await request("/batch-delete", {
        method: "POST",
        body: { stream_ids: modal.ids, force: Boolean(modal.force) },
      });
      const summary = (result && result.summary) || {};
      const deletedCount = Number(summary.deleted_count || 0);
      const messageCount = Number(summary.total_deleted_messages || 0);
      const actionCount = Number(summary.total_deleted_action_records || 0);
      const skipped = (result && result.skipped) || [];
      const failed = (result && result.failed) || [];
      modal.open = false;
      modal.submitting = false;
      modal.preview = null;
      renderModal();
      toast(
        `已删除 ${deletedCount} 个聊天流，清理 ${messageCount} 条消息、${actionCount} 条动作记录`,
        failed.length ? "info" : "success"
      );
      state.banner =
        skipped.length || failed.length
          ? { summary, skipped, failed }
          : null;
      state.selected.clear();
      state.editMode = false;
      await loadStreams();
    } catch (err) {
      modal.submitting = false;
      modal.error = (err && err.message) || "批量删除失败";
      renderModal();
    }
  }

  async function copyText(text) {
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
        await navigator.clipboard.writeText(text);
      } else {
        const helper = document.createElement("textarea");
        helper.value = text;
        helper.style.position = "fixed";
        helper.style.opacity = "0";
        app.appendChild(helper);
        helper.select();
        document.execCommand("copy");
        app.removeChild(helper);
      }
      toast("已复制 stream_id", "success");
    } catch (_err) {
      toast("复制失败，请手动选择复制", "error");
    }
  }

  function toggleRowSelection(streamId, checked) {
    if (checked === undefined) {
      if (state.selected.has(streamId)) state.selected.delete(streamId);
      else state.selected.add(streamId);
    } else if (checked) {
      state.selected.add(streamId);
    } else {
      state.selected.delete(streamId);
    }
    renderEditBar();
    renderList();
  }

  // ---------- 事件绑定 ----------

  on(el.refresh, "click", () => {
    loadStreams();
  });

  on(el.editToggle, "click", () => {
    state.editMode = !state.editMode;
    state.selected.clear();
    render();
  });

  on(el.searchInput, "input", () => {
    cancelTimer(searchTimer);
    searchTimer = later(() => {
      searchTimer = null;
      const next = (el.searchInput.value || "").trim();
      if (next === state.filters.keyword) return;
      state.filters.keyword = next;
      state.selected.clear();
      loadStreams();
    }, 200);
  });

  on(el.platformFilter, "change", () => {
    state.filters.platform = el.platformFilter.value || "";
    state.selected.clear();
    loadStreams();
  });

  on(el.chatTypeFilter, "change", () => {
    state.filters.chatType = el.chatTypeFilter.value || "";
    state.selected.clear();
    loadStreams();
  });

  on(el.bannerClose, "click", () => {
    state.banner = null;
    renderBanner();
  });

  on(el.selectAll, "change", () => {
    if (el.selectAll.checked) {
      for (const item of state.items) state.selected.add(item.stream_id);
    } else {
      for (const item of state.items) state.selected.delete(item.stream_id);
    }
    renderEditBar();
    renderList();
  });

  on(el.clearSelection, "click", () => {
    state.selected.clear();
    renderEditBar();
    renderList();
  });

  on(el.deleteSelected, "click", () => {
    openPreview();
  });

  on(el.list, "click", (event) => {
    const copyButton = event.target.closest && event.target.closest("[data-copy]");
    if (copyButton) {
      event.stopPropagation();
      copyText(copyButton.getAttribute("data-copy") || "");
      return;
    }
    if (!state.editMode) return;
    if (event.target.closest && event.target.closest("label.sc-row-check, input")) return;
    const row = event.target.closest && event.target.closest("[data-row-id]");
    if (!row) return;
    toggleRowSelection(row.getAttribute("data-row-id") || "");
  });

  on(el.list, "change", (event) => {
    const target = event.target;
    if (!target || !target.matches || !target.matches("[data-row-check]")) return;
    toggleRowSelection(target.getAttribute("data-row-check") || "", Boolean(target.checked));
  });

  on(el.modalClose, "click", closeModal);
  on(el.modalCancel, "click", closeModal);
  on(el.modalConfirm, "click", confirmDelete);

  on(el.modal, "click", (event) => {
    if (event.target === el.modal) closeModal();
  });

  on(el.previewExpand, "click", () => {
    state.modal.expanded = !state.modal.expanded;
    renderModal();
  });

  on(el.forceCheckbox, "change", () => {
    state.modal.force = Boolean(el.forceCheckbox.checked);
  });

  const onKeyDown = (event) => {
    if (event.key === "Escape" && state.modal.open) closeModal();
  };
  document.addEventListener("keydown", onKeyDown);
  disposers.push(() => document.removeEventListener("keydown", onKeyDown));

  render();
  loadStreams();
})();
