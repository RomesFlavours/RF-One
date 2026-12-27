"use strict";
document.querySelectorAll("[data-myrf-activity-form]").forEach(form => {
  const status = form.elements.status, next = form.elements.next_action;
  const evidence = form.elements.evidence, followup = form.elements.followup_date;
  const hint = form.querySelector("[data-myrf-status-hint]");
  const followupLabel = form.querySelector("[data-myrf-followup]");
  const hints = {
    IN_PROGRESS: "Describe your next step to keep the assignment moving.",
    WAITING: "Explain what you are waiting for, your next step and when you will check again.",
    BLOCKED: "Explain the problem, what you have tried and when you will follow up. This raises a management attention item.",
    DONE: "Report the observed result and evidence. Another authorized person must verify it."
  };
  function update() {
    const waiting = ["WAITING", "BLOCKED"].includes(status.value);
    next.required = status.value !== "DONE";
    evidence.required = status.value !== "IN_PROGRESS";
    followup.required = waiting;
    followup.disabled = !waiting;
    followupLabel.hidden = !waiting;
    hint.textContent = hints[status.value] || "";
  }
  status.addEventListener("change", update);
  update();
});
document.querySelectorAll("form[data-myrf-confirm]").forEach(form => {
  form.addEventListener("submit", event => {
    if (!window.confirm(form.dataset.myrfConfirm)) event.preventDefault();
  });
});
// Keep save feedback visible even when the row-return controller restores a deep scroll position.
document.querySelectorAll(".wrap > .info, .wrap > .error").forEach(message => {
  message.classList.add("myrf-save-feedback");
  message.setAttribute("role", message.classList.contains("error") ? "alert" : "status");
  const dismiss = document.createElement("button");
  dismiss.type = "button";
  dismiss.className = "btn-secondary myrf-feedback-dismiss";
  dismiss.textContent = "Dismiss";
  dismiss.addEventListener("click", () => message.remove());
  message.append(dismiss);
});
