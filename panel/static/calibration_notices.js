/* 只在前台有校准提示或打开校准中心时读取本机进度。 */
(() => {
  const notices = document.querySelector("[data-cal-status-url]");
  const center = notices.parentElement?.querySelector("[data-cal-center-status]");
  const onboarding = notices.querySelector("[data-cal-onboarding]");
  const packPrompt = notices.querySelector("[data-cal-pack-prompt]");
  const form = onboarding?.querySelector("form");
  const dismiss = form?.querySelector("[data-cal-dismiss]");
  const error = onboarding?.querySelector("[data-cal-error]");
  const wizard = center?.querySelector("[data-cal-center-wizard]");
  const start = center?.querySelector("[data-cal-start-wizard]");
  const stop = center?.querySelector("[data-cal-stop-wizard]");
  const wizardError = center?.querySelector("[data-cal-wizard-error]");
  const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
  let resolutionAlert = notices.querySelector("[data-cal-res-alert]");
  let aspectAlert = notices.querySelector("[data-cal-aspect-alert]");
  let timer, pollRequest, submitting = false;

  function visible(notice) {
    return notice && !notice.hidden && !notice.inert && notice.getClientRects().length > 0;
  }

  function canPoll() {
    return document.visibilityState === "visible" &&
      (visible(onboarding) || visible(resolutionAlert) || visible(aspectAlert) || visible(packPrompt) || visible(center));
  }

  function hide(notice) {
    if (!visible(notice)) return;
    if (notice.contains(document.activeElement)) {
      const main = notices.parentElement;
      main.tabIndex = -1;
      main.focus({ preventScroll: true });
    }
    notice.inert = true;
    const finish = () => { notice.hidden = true; };
    if (reducedMotion.matches || !notice.animate) {
      finish();
      return;
    }
    notice.animate([{ opacity: 1 }, { opacity: 0, transform: "translateY(-4px)" }],
      { duration: 160, easing: "ease-out", fill: "forwards" }).finished.then(finish, finish);
  }

  function setText(element, value) {
    if (element.textContent !== value) element.textContent = value;
  }

  function updateWizard(status) {
    if (!wizard || !start) return;
    const active = Boolean(status.guided_calibration_active);
    start.disabled = active;
    start.setAttribute("aria-expanded", String(active));
    if (!active && document.activeElement === stop) start.focus();
    wizard.hidden = !active;
    notices.toggleAttribute("data-cal-guided", active);
    const wizardSteps = Array.isArray(status.wizard_steps) ? status.wizard_steps : [];
    const steps = new Map(wizardSteps.map((step) => [step.key, step]));
    wizard.querySelectorAll("[data-cal-wizard-step]").forEach((row) => {
      const step = steps.get(row.dataset.calWizardStep);
      if (!step) return;
      const { done, current } = step;
      row.classList.toggle("is-ready", done);
      if (current) row.setAttribute("aria-current", "step");
      else row.removeAttribute("aria-current");
      row.querySelector("[data-cal-wizard-check]").hidden = !done;
    });
    wizard.querySelector("[data-cal-wizard-progress]").value = wizardSteps.filter((step) => step.done).length;
    wizard.querySelector("[data-cal-wizard-complete]").hidden = !status.wizard_completed;
  }

  function update(status) {
    const size = status.current_screen_size?.join("×") || "—";
    packPrompt.hidden = !status.prompt_pack_after_match;
    if (center) {
      setText(center.querySelector("[data-cal-center-resolution]"), size);
      setText(center.querySelector("[data-cal-center-event]"), status.last_event || "—");
      const aspect = center.querySelector("[data-cal-center-aspect]");
      aspect.parentElement.dataset.ratioTone = status.ratio_source_tone;
      setText(aspect, status.ratio_source_label);
      updateWizard(status);
      center.querySelectorAll("[data-cal-center-page]").forEach((page) => {
        const key = page.dataset.calCenterPage;
        const ready = Boolean(status[`${key}_ready`]);
        const sizes = status[`${key}_sizes`] || [];
        const singleReady = key === "pack_reward" && Boolean(status.pack_single_ready);
        page.classList.toggle("is-ready", ready);
        setText(page.querySelector("[data-cal-center-badge]"), ready ? "已校准" : singleReady ? "单包已校准" : "待校准");
        setText(page.querySelector("[data-cal-sizes]"), sizes.map((resolution) => resolution.join("×")).join("、") || "—");
        if (key === "pack_reward") {
          const detail = page.querySelector("[data-cal-center-reward-detail]");
          const missing = ready ? [] : (status.pack_reward_missing || []);
          const missingText = missing.length ? `缺：${missing.join("、")}` : "";
          const pendingText = !ready && singleReady ? "待批量校准" : "";
          const text = missing.length <= 2 ? missingText || pendingText : pendingText;
          setText(detail, text);
          detail.hidden = !text;
          detail.title = missingText;
        }
      });
    }
    if (wizard && status.guided_calibration_active) return;
    if (status.needs_ranked_calibration) {
      if (!aspectAlert || aspectAlert.inert) {
        const template = notices.querySelector("[data-cal-aspect-template]");
        aspectAlert?.remove();
        aspectAlert = template.content.firstElementChild.cloneNode(true);
        aspectAlert.setAttribute("data-cal-aspect-alert", "");
      }
      setText(aspectAlert.querySelector("[data-cal-aspect-label]"), status.detected_aspect_label || "—");
      aspectAlert.querySelectorAll("[data-cal-core-pending]").forEach((item) => {
        item.hidden = !status.pending_core_types.includes(item.dataset.calCorePending);
      });
      if (!aspectAlert.isConnected) notices.append(aspectAlert);
      hide(onboarding);
      hide(resolutionAlert);
      return;
    }
    hide(aspectAlert);
    if (visible(onboarding)) {
      onboarding.querySelectorAll("[data-cal-step]").forEach((step) => {
        const ready = status[`${step.dataset.calStep}_ready`];
        setText(step, ready ? `已校准 · ${size}` : step.dataset.pendingText);
        step.classList.toggle("is-ready", ready);
      });
      if (status.both_ready || !status.should_show_onboarding) hide(onboarding);
    }
    if (status.both_ready || status.should_show_onboarding || !status.resolution_changed) {
      hide(resolutionAlert);
      return;
    }
    if (!resolutionAlert || resolutionAlert.inert) {
      const template = notices.querySelector("[data-cal-res-template]");
      resolutionAlert?.remove();
      resolutionAlert = template.content.firstElementChild.cloneNode(true);
      resolutionAlert.setAttribute("data-cal-res-alert", "");
    }
    setText(resolutionAlert.querySelector("[data-cal-resolution]"), size);
    resolutionAlert.querySelectorAll("[data-cal-pending]").forEach((item) => {
      item.hidden = !status.pending_types.includes(item.dataset.calPending);
    });
    if (!resolutionAlert.isConnected) notices.append(resolutionAlert);
  }

  async function requestStatus(url, options) {
    const response = await fetch(url, options);
    if (response.ok) {
      const data = await response.json();
      if (data.ok && data.status) return data.status;
    }
    throw new Error("无法读取校准状态");
  }

  function schedulePoll() {
    clearTimeout(timer);
    if (!pollRequest && !submitting && canPoll()) timer = setTimeout(poll, 5000);
  }

  async function poll() {
    if (!canPoll()) return;
    const controller = pollRequest = new AbortController();
    try {
      const status = await requestStatus(notices.dataset.calStatusUrl, { signal: controller.signal });
      if (!controller.signal.aborted) update(status);
    } catch {
      // 下次轮询重试，保留现在显示的进度。
    } finally {
      pollRequest = null;
      schedulePoll();
    }
  }

  function bindStatusForm(statusForm, button, errorOutput, message, nextFocus) {
    statusForm?.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (submitting) return;
      submitting = true;
      button.disabled = true;
      errorOutput.textContent = "";
      errorOutput.hidden = true;
      clearTimeout(timer);
      pollRequest?.abort();
      try {
        update(await requestStatus(statusForm.action, {
          method: "POST",
          headers: { "X-Evo-Fetch": "1" },
          body: new URLSearchParams(new FormData(statusForm)),
        }));
        nextFocus?.focus();
      } catch {
        errorOutput.hidden = false;
        errorOutput.textContent = message;
      } finally {
        button.disabled = button === start && !wizard?.hidden;
        submitting = false;
        schedulePoll();
      }
    });
  }

  bindStatusForm(form, dismiss, error, "没能关闭提示，请重试。");
  bindStatusForm(start?.form, start, wizardError, "没能开启自动校准向导，请重试。", stop);
  bindStatusForm(stop?.form, stop, wizardError, "没能收起自动校准向导，请重试。", start);

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible") pollRequest?.abort();
    schedulePoll();
  });
  schedulePoll();
})();
