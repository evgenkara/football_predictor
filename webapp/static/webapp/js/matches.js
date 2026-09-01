import { getMatches } from "./api.js";
import { setPageState } from "./ui.js";

const PAGE_SIZE = 100;
const STATUS_LABELS = Object.freeze({
    scheduled: "Scheduled",
    live: "LIVE",
    finished: "FT",
    postponed: "Postponed",
    cancelled: "Cancelled",
    interrupted: "Interrupted",
    suspended: "Suspended",
    abandoned: "Abandoned",
    awarded: "Awarded",
    walkover: "Walkover",
    unknown: "Status unknown",
});

const selectedDateFormatter = new Intl.DateTimeFormat(undefined, {
    weekday: "short",
    day: "numeric",
    month: "short",
    timeZone: "UTC",
});
const kickoffFormatter = new Intl.DateTimeFormat(undefined, {
    weekday: "short",
    hour: "2-digit",
    minute: "2-digit",
});

function createElement(tagName, className = "", text = null) {
    const element = document.createElement(tagName);
    if (className) {
        element.className = className;
    }
    if (text !== null) {
        element.textContent = text;
    }
    return element;
}

function parseApiDate(value) {
    const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
    if (!match) {
        return null;
    }

    const date = new Date(Date.UTC(
        Number(match[1]),
        Number(match[2]) - 1,
        Number(match[3]),
    ));
    return date.toISOString().slice(0, 10) === value ? date : null;
}

export function getTodayApiDate(now = new Date()) {
    return now.toISOString().slice(0, 10);
}

export function shiftApiDate(value, dayDelta) {
    const date = parseApiDate(value);
    if (!date) {
        throw new TypeError("Expected a UTC API date in YYYY-MM-DD format.");
    }
    date.setUTCDate(date.getUTCDate() + dayDelta);
    return date.toISOString().slice(0, 10);
}

function formatSelectedDate(value) {
    const date = parseApiDate(value);
    return date ? selectedDateFormatter.format(date) : value;
}

function kickoffTimestamp(match) {
    const timestamp = Date.parse(match.kickoff_at);
    return Number.isNaN(timestamp) ? Number.POSITIVE_INFINITY : timestamp;
}

function compareMatches(left, right) {
    const kickoffDifference = kickoffTimestamp(left) - kickoffTimestamp(right);
    if (kickoffDifference !== 0) {
        return kickoffDifference;
    }
    return Number(left.id) - Number(right.id);
}

export function groupMatchesByTournament(matches) {
    const groups = new Map();

    for (const match of matches) {
        const tournament = match.tournament || {};
        const key = String(tournament.id ?? "unknown");
        if (!groups.has(key)) {
            groups.set(key, {
                tournament,
                matches: [],
            });
        }
        groups.get(key).matches.push(match);
    }

    return Array.from(groups.values())
        .map((group) => ({
            ...group,
            matches: group.matches.sort(compareMatches),
        }))
        .sort((left, right) => compareMatches(left.matches[0], right.matches[0]));
}

function statusLabel(status) {
    return STATUS_LABELS[status] || STATUS_LABELS.unknown;
}

function createKickoff(match) {
    const date = new Date(match.kickoff_at);
    if (Number.isNaN(date.getTime())) {
        return createElement("span", "match-card__kickoff", "Time TBC");
    }

    const time = createElement("time", "match-card__kickoff", kickoffFormatter.format(date));
    time.dateTime = match.kickoff_at;
    time.title = `Kickoff in your local timezone: ${date.toLocaleString()}`;
    return time;
}

function hasCompleteScore(match) {
    return match.status !== "scheduled"
        && Number.isFinite(match.score?.home)
        && Number.isFinite(match.score?.away);
}

function createTeamRow(team, score, showScore) {
    const row = createElement("div", "match-card__team");
    const teamName = createElement("span", "match-card__team-name", team?.name || "Unknown team");
    row.append(teamName);

    if (showScore) {
        row.append(createElement("strong", "match-card__score", String(score)));
    }

    return row;
}

export function createMatchCard(match) {
    const homeName = match.home_team?.name || "Unknown home team";
    const awayName = match.away_team?.name || "Unknown away team";
    const label = statusLabel(match.status);
    const card = createElement("a", "match-card");
    card.href = `/matches/${encodeURIComponent(String(match.id))}/`;
    card.setAttribute("aria-label", `${homeName} versus ${awayName}, ${label}`);

    const meta = createElement("div", "match-card__meta");
    meta.append(createKickoff(match));
    const status = createElement(
        "span",
        `status-pill status-pill--${match.status || "unknown"}`,
        label,
    );
    meta.append(status);

    const teams = createElement("div", "match-card__teams");
    const showScore = hasCompleteScore(match);
    teams.append(
        createTeamRow(match.home_team, match.score?.home, showScore),
        createTeamRow(match.away_team, match.score?.away, showScore),
    );

    const arrow = createElement("span", "match-card__arrow", "›");
    arrow.setAttribute("aria-hidden", "true");
    card.append(meta, teams, arrow);
    return card;
}

function createTournamentGroup(group) {
    const section = createElement("section", "tournament-group");
    const header = createElement("header", "tournament-group__header");
    const heading = createElement(
        "h2",
        "tournament-group__name",
        group.tournament.name || "Tournament",
    );
    header.append(heading);

    if (group.tournament.country_code) {
        header.append(createElement(
            "span",
            "tournament-group__country",
            group.tournament.country_code,
        ));
    }

    const list = createElement("div", "match-list");
    for (const match of group.matches) {
        list.append(createMatchCard(match));
    }

    section.append(header, list);
    return section;
}

function assertPagination(payload) {
    if (!payload
        || !Number.isInteger(payload.count)
        || payload.count < 0
        || !Array.isArray(payload.results)
        || !(payload.next === null || typeof payload.next === "string")) {
        throw new TypeError("The matches API returned an invalid paginated response.");
    }
}

export async function fetchAllMatches(date, signal) {
    const matches = [];
    let page = 1;
    let expectedPages = null;

    while (true) {
        const payload = await getMatches({ date, page, pageSize: PAGE_SIZE, signal });
        assertPagination(payload);

        if (expectedPages === null) {
            expectedPages = Math.ceil(payload.count / PAGE_SIZE);
        }
        matches.push(...payload.results);

        if (payload.next === null) {
            break;
        }

        page += 1;
        if (page > expectedPages) {
            throw new TypeError("The matches API returned inconsistent pagination metadata.");
        }
    }

    return matches;
}

export function initializeMatchCenter() {
    const root = document.querySelector("#match-center");
    if (!root) {
        return;
    }

    const dateInput = root.querySelector("#match-date");
    const dateLabel = root.querySelector("#selected-date-label");
    const results = root.querySelector("#match-groups");
    const retryButton = root.querySelector("#retry-matches");
    let selectedDate = getTodayApiDate();
    let requestGeneration = 0;
    let activeController = null;

    function synchronizeDateControls() {
        dateInput.value = selectedDate;
        dateLabel.textContent = formatSelectedDate(selectedDate);
        dateLabel.dateTime = selectedDate;
    }

    function renderMatches(matches) {
        results.replaceChildren();
        for (const group of groupMatchesByTournament(matches)) {
            results.append(createTournamentGroup(group));
        }
    }

    async function loadSelectedDate() {
        requestGeneration += 1;
        const generation = requestGeneration;
        activeController?.abort();
        activeController = new AbortController();
        setPageState("loading");

        try {
            const matches = await fetchAllMatches(selectedDate, activeController.signal);
            if (generation !== requestGeneration) {
                return;
            }

            if (matches.length === 0) {
                results.replaceChildren();
                setPageState("empty");
                return;
            }

            renderMatches(matches);
            setPageState("ready");
        } catch (error) {
            if (generation !== requestGeneration || activeController.signal.aborted) {
                return;
            }
            console.info("Magicscore matches request unavailable.", error);
            setPageState("error", {
                title: "Unable to load matches.",
                message: "The selected date could not be loaded. Please try again.",
            });
        }
    }

    function selectDate(value) {
        if (!parseApiDate(value)) {
            return;
        }
        selectedDate = value;
        synchronizeDateControls();
        loadSelectedDate();
    }

    for (const control of root.querySelectorAll("[data-date-action]")) {
        control.addEventListener("click", () => {
            const action = control.dataset.dateAction;
            if (action === "previous") {
                selectDate(shiftApiDate(selectedDate, -1));
            } else if (action === "next") {
                selectDate(shiftApiDate(selectedDate, 1));
            } else if (action === "today") {
                selectDate(getTodayApiDate());
            }
        });
    }

    dateInput.addEventListener("change", () => selectDate(dateInput.value));
    retryButton.addEventListener("click", loadSelectedDate);
    synchronizeDateControls();
    loadSelectedDate();
}
