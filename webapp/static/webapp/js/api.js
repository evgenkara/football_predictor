const API_ROOT = "/api/v1/";
const DEFAULT_TIMEOUT_MS = 8000;

export class ApiError extends Error {
    constructor(message, { status = null, path = null, cause = null } = {}) {
        super(message, { cause });
        this.name = "ApiError";
        this.status = status;
        this.path = path;
    }
}

export function buildApiUrl(path = "") {
    const apiBase = new URL(API_ROOT, window.location.origin);
    const url = new URL(path, apiBase);

    if (url.origin !== window.location.origin || !url.pathname.startsWith(API_ROOT)) {
        throw new ApiError("Only Magicscore API v1 paths are allowed.", { path });
    }

    return `${url.pathname}${url.search}`;
}

export async function apiGet(
    path,
    { signal = null, timeoutMs = DEFAULT_TIMEOUT_MS, headers = {} } = {},
) {
    const url = buildApiUrl(path);
    const controller = new AbortController();
    let timedOut = false;
    const forwardAbort = () => controller.abort(signal.reason);

    if (signal) {
        if (signal.aborted) {
            forwardAbort();
        } else {
            signal.addEventListener("abort", forwardAbort, { once: true });
        }
    }

    const timeoutId = window.setTimeout(() => {
        timedOut = true;
        controller.abort();
    }, timeoutMs);

    try {
        const response = await fetch(url, {
            method: "GET",
            headers: { Accept: "application/json", ...headers },
            credentials: "same-origin",
            signal: controller.signal,
        });

        let payload;
        try {
            payload = await response.json();
        } catch (error) {
            throw new ApiError("The API returned an invalid JSON response.", {
                status: response.status,
                path: url,
                cause: error,
            });
        }

        if (!response.ok) {
            throw new ApiError(`API request failed with status ${response.status}.`, {
                status: response.status,
                path: url,
            });
        }

        return payload;
    } catch (error) {
        if (error instanceof ApiError) {
            throw error;
        }

        const message = timedOut
            ? "The API request timed out."
            : "The API request could not be completed.";
        throw new ApiError(message, { path: url, cause: error });
    } finally {
        window.clearTimeout(timeoutId);
        signal?.removeEventListener("abort", forwardAbort);
    }
}

export function getHealth(options = {}) {
    return apiGet("health/", { timeoutMs: 5000, ...options });
}

export function getMatches({ date, page = 1, pageSize = 100, signal = null }) {
    const query = new URLSearchParams({
        date,
        page: String(page),
        page_size: String(pageSize),
    });

    return apiGet(`matches/?${query.toString()}`, { signal });
}

function canonicalMatchPath(id, suffix = "") {
    const canonicalId = Number(id);
    if (!Number.isSafeInteger(canonicalId) || canonicalId < 1) {
        throw new TypeError("A positive canonical match ID is required.");
    }

    return `matches/${encodeURIComponent(String(canonicalId))}/${suffix}`;
}

export function getMatch(id, options = {}) {
    return apiGet(canonicalMatchPath(id), options);
}

export function getMatchStatistics(id, options = {}) {
    return apiGet(canonicalMatchPath(id, "statistics/"), options);
}

export function getMatchPredictions(id, options = {}) {
    return apiGet(canonicalMatchPath(id, "predictions/"), options);
}
