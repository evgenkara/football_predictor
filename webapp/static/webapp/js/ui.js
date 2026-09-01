const PAGE_STATES = ["loading", "error", "empty", "ready"];

export function setApiStatus(state, label) {
    const status = document.querySelector("#api-status");
    if (!status) {
        return;
    }

    status.dataset.state = state;
    const labelElement = status.querySelector("[data-status-label]");
    if (labelElement) {
        labelElement.textContent = label;
    }
}

export function setPageState(state, { title = null, message = null } = {}) {
    if (!PAGE_STATES.includes(state)) {
        throw new TypeError(`Unknown page state: ${state}`);
    }

    for (const candidate of PAGE_STATES) {
        const panel = document.querySelector(`#page-${candidate}`);
        if (panel) {
            panel.hidden = candidate !== state;
        }
    }

    const activePanel = document.querySelector(`#page-${state}`);
    const stateRegion = document.querySelector("#match-center-state");
    const titleElement = activePanel?.querySelector("[data-state-title]");
    const messageElement = activePanel?.querySelector("[data-state-message]");

    if (stateRegion) {
        stateRegion.setAttribute("aria-busy", String(state === "loading"));
    }

    if (title && titleElement) {
        titleElement.textContent = title;
    }
    if (message && messageElement) {
        messageElement.textContent = message;
    }
}
