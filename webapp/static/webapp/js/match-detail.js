import {
    ApiError,
    getHealth,
    getMatch,
    getMatchPredictions,
    getMatchStatistics,
} from "./api.js";
import { setApiStatus } from "./ui.js";

const STATUS_LABELS = Object.freeze({
    scheduled: "Scheduled",
    live: "Live",
    finished: "Full time",
    postponed: "Postponed",
    cancelled: "Cancelled",
    interrupted: "Interrupted",
    suspended: "Suspended",
    abandoned: "Abandoned",
    awarded: "Awarded",
    walkover: "Walkover",
    unknown: "Status unknown",
});

const STATISTIC_ROWS = Object.freeze([
    { label: "Expected goals (xG)", path: ["expected_goals"], format: "decimal" },
    { label: "Shots", path: ["shots", "total"], format: "count" },
    { label: "On target", path: ["shots", "on_target"], format: "count" },
    { label: "Off target", path: ["shots", "off_target"], format: "count" },
    { label: "Blocked shots", path: ["shots", "blocked"], format: "count" },
    { label: "Shots inside box", path: ["shots", "inside_box"], format: "count" },
    { label: "Shots outside box", path: ["shots", "outside_box"], format: "count" },
    { label: "Possession", path: ["possession"], format: "percent" },
    { label: "Corners", path: ["corners"], format: "count" },
    { label: "Offsides", path: ["offsides"], format: "count" },
    { label: "Fouls", path: ["fouls"], format: "count" },
    { label: "Yellow cards", path: ["cards", "yellow"], format: "count" },
    { label: "Red cards", path: ["cards", "red"], format: "count" },
    { label: "Goalkeeper saves", path: ["goalkeeping", "saves"], format: "count" },
    { label: "Goals prevented", path: ["goalkeeping", "goals_prevented"], format: "decimal" },
    { label: "Passes", path: ["passing", "total"], format: "count" },
    { label: "Accurate passes", path: ["passing", "accurate"], format: "count" },
    { label: "Pass accuracy", path: ["passing", "accuracy_percent"], format: "percent" },
]);

const localDateTimeFormatter = new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
});
const numberFormatter = new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 });
const decimalFormatter = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });
const percentageFormatter = new Intl.NumberFormat(undefined, {
    minimumFractionDigits: 0,
    maximumFractionDigits: 1,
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

function finiteNumber(value) {
    return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function statusDetails(value) {
    const status = Object.hasOwn(STATUS_LABELS, value) ? value : "unknown";
    return { status, label: STATUS_LABELS[status] };
}

function formatDateTime(value) {
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) {
        return null;
    }
    return { date, text: localDateTimeFormatter.format(date) };
}

function createLocalTime(value, fallback = "Time TBC") {
    const formatted = formatDateTime(value);
    if (!formatted) {
        return createElement("span", "", fallback);
    }

    const time = createElement("time", "", formatted.text);
    time.dateTime = value;
    time.title = `Your local timezone: ${formatted.date.toLocaleString()}`;
    return time;
}

function setPrimaryState(state) {
    const root = document.querySelector("#match-detail");
    for (const candidate of ["loading", "error", "not-found", "ready"]) {
        const panel = root?.querySelector(`#match-${candidate}`);
        if (panel) {
            panel.hidden = candidate !== state;
        }
    }
    root?.setAttribute("aria-busy", String(state === "loading"));
}

function setSectionState(sectionName, state) {
    const section = document.querySelector(`#${sectionName}`);
    for (const panel of section?.querySelectorAll(`[data-${sectionName}-state]`) || []) {
        panel.hidden = panel.dataset[`${sectionName}State`] !== state;
    }
    section?.setAttribute("aria-busy", String(state === "loading"));
}

function renderMatch(match) {
    const homeName = match.home_team?.name || "Unknown home team";
    const awayName = match.away_team?.name || "Unknown away team";
    const tournamentName = match.tournament?.name || "Tournament unavailable";
    const countryCode = match.tournament?.country_code;
    const tournamentLabel = countryCode
        ? `${tournamentName} · ${countryCode}`
        : tournamentName;
    const seasonName = match.season?.name || "Season unavailable";
    const { status, label: statusLabel } = statusDetails(match.status);

    document.querySelector("#match-home-team").textContent = homeName;
    document.querySelector("#match-away-team").textContent = awayName;
    document.querySelector("#match-title").textContent = `${homeName} versus ${awayName}`;
    document.querySelector("#match-tournament").textContent = tournamentLabel;
    document.querySelector("#match-season").textContent = seasonName;
    document.querySelector("#statistics-home-team").textContent = homeName;
    document.querySelector("#statistics-away-team").textContent = awayName;

    const statusElement = document.querySelector("#match-status");
    statusElement.className = `status-pill status-pill--${status}`;
    statusElement.textContent = statusLabel;

    const homeScore = finiteNumber(match.score?.home);
    const awayScore = finiteNumber(match.score?.away);
    const showScore = status !== "scheduled" && homeScore !== null && awayScore !== null;
    const score = document.querySelector("#match-score");
    score.textContent = showScore
        ? `${homeScore} : ${awayScore}`
        : (status === "scheduled" ? "vs" : "—");
    score.setAttribute(
        "aria-label",
        showScore
            ? `${homeName} ${homeScore}, ${awayName} ${awayScore}`
            : `${homeName} versus ${awayName}, ${statusLabel}`,
    );

    const kickoff = document.querySelector("#match-kickoff");
    kickoff.replaceChildren(createLocalTime(match.kickoff_at));

    document.querySelector("#overview-tournament").textContent = tournamentLabel;
    document.querySelector("#overview-match-id").textContent = String(match.id);
    document.querySelector("#overview-season").textContent = seasonName;
    document.querySelector("#overview-status").textContent = statusLabel;
    document.querySelector("#overview-kickoff").replaceChildren(createLocalTime(match.kickoff_at));
}

function statisticPair(statistics, path) {
    let value = statistics;
    for (const segment of path) {
        value = value?.[segment];
    }
    return value && typeof value === "object" ? value : {};
}

function formatStatistic(value, format) {
    const numericValue = finiteNumber(value);
    if (numericValue === null) {
        return "—";
    }
    if (format === "percent") {
        return `${percentageFormatter.format(numericValue)}%`;
    }
    if (format === "decimal") {
        return decimalFormatter.format(numericValue);
    }
    return numberFormatter.format(numericValue);
}

function renderStatistics(statistics) {
    const rows = document.querySelector("#statistics-rows");
    rows.replaceChildren();

    for (const definition of STATISTIC_ROWS) {
        const pair = statisticPair(statistics, definition.path);
        const row = createElement("tr");
        const label = createElement("th", "statistics-table__metric", definition.label);
        label.scope = "row";
        row.append(
            label,
            createElement("td", "statistics-table__value", formatStatistic(pair.home, definition.format)),
            createElement("td", "statistics-table__value", formatStatistic(pair.away, definition.format)),
        );
        rows.append(row);
    }
}

function formatProbability(value) {
    const probability = finiteNumber(value);
    if (probability === null || probability < 0 || probability > 1) {
        return null;
    }
    return `${percentageFormatter.format(probability * 100)}%`;
}

function createProbabilityRow(label, value) {
    const formatted = formatProbability(value);
    if (formatted === null) {
        return null;
    }

    const row = createElement("div", "probability-row");
    const header = createElement("div", "probability-row__header");
    header.append(
        createElement("span", "probability-row__label", label),
        createElement("strong", "probability-row__value", formatted),
    );
    const track = createElement("div", "probability-row__track");
    track.setAttribute("aria-hidden", "true");
    const fill = createElement("span", "probability-row__fill");
    fill.style.width = `${Math.max(0, Math.min(100, value * 100))}%`;
    track.append(fill);
    row.append(header, track);
    return row;
}

function createMarketCard(title) {
    const card = createElement("section", "prediction-card");
    card.append(createElement("h3", "prediction-card__title", title));
    return card;
}

function appendProbabilityPair(card, pair, overLabel, underLabel) {
    const over = createProbabilityRow(overLabel, pair?.over);
    const under = createProbabilityRow(underLabel, pair?.under);
    if (!over || !under) {
        return false;
    }
    card.append(over, under);
    return true;
}

function renderMatchResult(markets, match, container) {
    const result = markets.match_result;
    if (!result || typeof result !== "object") {
        return false;
    }
    const rows = [
        createProbabilityRow(match.home_team?.name || "Home", result.home),
        createProbabilityRow("Draw", result.draw),
        createProbabilityRow(match.away_team?.name || "Away", result.away),
    ];
    if (rows.some((row) => row === null)) {
        return false;
    }
    const card = createMarketCard("Match result");
    card.append(...rows);
    container.append(card);
    return true;
}

function sortedGoalLines(lines) {
    return Object.keys(lines).sort((left, right) => Number(left) - Number(right));
}

function renderTotalGoals(markets, container) {
    const lines = markets.total_goals;
    if (!lines || typeof lines !== "object") {
        return false;
    }
    const card = createMarketCard("Total goals");
    let rendered = false;
    for (const line of sortedGoalLines(lines)) {
        const group = createElement("div", "prediction-line");
        group.append(createElement("h4", "prediction-line__title", `${line} goals`));
        if (appendProbabilityPair(group, lines[line], `Over ${line}`, `Under ${line}`)) {
            card.append(group);
            rendered = true;
        }
    }
    if (rendered) {
        container.append(card);
    }
    return rendered;
}

function renderBothTeamsToScore(markets, container) {
    const pair = markets.both_teams_to_score;
    if (!pair || typeof pair !== "object") {
        return false;
    }
    const yes = createProbabilityRow("Yes", pair.yes);
    const no = createProbabilityRow("No", pair.no);
    if (!yes || !no) {
        return false;
    }
    const card = createMarketCard("Both teams to score");
    card.append(yes, no);
    container.append(card);
    return true;
}

function renderTeamTotals(markets, match, container) {
    const totals = markets.team_totals;
    if (!totals || typeof totals !== "object") {
        return false;
    }
    let rendered = false;
    const sides = [
        ["home", match.home_team?.name || "Home team"],
        ["away", match.away_team?.name || "Away team"],
    ];
    for (const [side, teamName] of sides) {
        const lines = totals[side];
        if (!lines || typeof lines !== "object") {
            continue;
        }
        const card = createMarketCard(`${teamName} total goals`);
        let sideRendered = false;
        for (const line of sortedGoalLines(lines)) {
            const group = createElement("div", "prediction-line");
            group.append(createElement("h4", "prediction-line__title", `${line} goals`));
            if (appendProbabilityPair(group, lines[line], `Over ${line}`, `Under ${line}`)) {
                card.append(group);
                sideRendered = true;
            }
        }
        if (sideRendered) {
            container.append(card);
            rendered = true;
        }
    }
    return rendered;
}

function renderPredictions(payload, match) {
    const markets = payload.prediction?.markets;
    if (!markets || typeof markets !== "object") {
        throw new TypeError("The prediction API returned an invalid public market payload.");
    }

    const container = document.querySelector("#prediction-markets");
    container.replaceChildren();
    const rendered = [
        renderMatchResult(markets, match, container),
        renderTotalGoals(markets, container),
        renderBothTeamsToScore(markets, container),
        renderTeamTotals(markets, match, container),
    ].some(Boolean);
    if (!rendered) {
        throw new TypeError("The prediction API returned no supported public markets.");
    }

    const generated = document.querySelector("#prediction-generated");
    const generatedTime = formatDateTime(payload.generated_at);
    generated.replaceChildren();
    if (generatedTime) {
        generated.append("Prediction generated: ", createLocalTime(payload.generated_at));
        generated.hidden = false;
    } else {
        generated.hidden = true;
    }
}

async function initializeHealth() {
    setApiStatus("checking", "Checking API");
    try {
        const health = await getHealth();
        setApiStatus(health.status === "ok" ? "online" : "degraded", health.status === "ok" ? "API online" : "API degraded");
    } catch (error) {
        console.info("Magicscore API health check unavailable.", error);
        setApiStatus("offline", "API offline");
    }
}

export function initializeMatchDetail() {
    const root = document.querySelector("#match-detail");
    const idScript = document.querySelector("#match-detail-id");
    if (!root || !idScript) {
        return;
    }

    const matchId = JSON.parse(idScript.textContent);
    let currentMatch = null;
    let primaryGeneration = 0;
    let statisticsGeneration = 0;
    let predictionsGeneration = 0;
    let primaryController = null;
    let statisticsController = null;
    let predictionsController = null;

    async function loadStatistics(match, pageGeneration) {
        const generation = ++statisticsGeneration;
        statisticsController?.abort();
        statisticsController = new AbortController();
        const controller = statisticsController;
        setSectionState("statistics", "loading");

        try {
            const payload = await getMatchStatistics(match.id, { signal: controller.signal });
            if (pageGeneration !== primaryGeneration || generation !== statisticsGeneration) {
                return;
            }
            if (payload.available !== true || !payload.statistics) {
                setSectionState("statistics", "unavailable");
                return;
            }
            renderStatistics(payload.statistics);
            setSectionState("statistics", "ready");
        } catch (error) {
            if (controller.signal.aborted || pageGeneration !== primaryGeneration || generation !== statisticsGeneration) {
                return;
            }
            console.info("Magicscore match statistics request unavailable.", error);
            setSectionState("statistics", "error");
        }
    }

    async function loadPredictions(match, pageGeneration) {
        const generation = ++predictionsGeneration;
        predictionsController?.abort();
        predictionsController = new AbortController();
        const controller = predictionsController;
        setSectionState("predictions", "loading");

        try {
            const payload = await getMatchPredictions(match.id, { signal: controller.signal });
            if (pageGeneration !== primaryGeneration || generation !== predictionsGeneration) {
                return;
            }
            if (payload.available !== true || !payload.prediction) {
                document.querySelector("#prediction-generated").hidden = true;
                setSectionState("predictions", "unavailable");
                return;
            }
            renderPredictions(payload, match);
            setSectionState("predictions", "ready");
        } catch (error) {
            if (controller.signal.aborted || pageGeneration !== primaryGeneration || generation !== predictionsGeneration) {
                return;
            }
            console.info("Magicscore match prediction request unavailable.", error);
            setSectionState("predictions", "error");
        }
    }

    async function loadMatch() {
        const generation = ++primaryGeneration;
        primaryController?.abort();
        statisticsController?.abort();
        predictionsController?.abort();
        primaryController = new AbortController();
        const controller = primaryController;
        currentMatch = null;
        setPrimaryState("loading");

        try {
            const match = await getMatch(matchId, { signal: controller.signal });
            if (generation !== primaryGeneration) {
                return;
            }
            currentMatch = match;
            renderMatch(match);
            setPrimaryState("ready");
            await Promise.allSettled([
                loadStatistics(match, generation),
                loadPredictions(match, generation),
            ]);
        } catch (error) {
            if (controller.signal.aborted || generation !== primaryGeneration) {
                return;
            }
            if (error instanceof ApiError && error.status === 404) {
                setPrimaryState("not-found");
                return;
            }
            console.info("Magicscore match request unavailable.", error);
            setPrimaryState("error");
        }
    }

    document.querySelector("#retry-match").addEventListener("click", loadMatch);
    document.querySelector("#retry-statistics").addEventListener("click", () => {
        if (currentMatch) {
            loadStatistics(currentMatch, primaryGeneration);
        }
    });
    document.querySelector("#retry-predictions").addEventListener("click", () => {
        if (currentMatch) {
            loadPredictions(currentMatch, primaryGeneration);
        }
    });

    const backLink = document.querySelector("#back-to-matches");
    backLink.addEventListener("click", (event) => {
        let referrer;
        try {
            referrer = document.referrer ? new URL(document.referrer) : null;
        } catch (error) {
            referrer = null;
        }
        if (window.history.length > 1 && referrer?.origin === window.location.origin) {
            event.preventDefault();
            window.history.back();
        }
    });

    loadMatch();
}

initializeHealth();
initializeMatchDetail();
