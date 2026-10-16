(function () {
    "use strict";

    const LIVE_INTERVAL = 15000;
    const NON_LIVE_INTERVAL = 30000;

    function getPage() {
        return document.querySelector(".mc-page");
    }

    function getText(key, fallback) {
        const page = getPage();
        return page?.dataset?.[key] || fallback;
    }

    function initSectionNavigation() {
        const links = Array.from(document.querySelectorAll(".mc2-nav a[href^='#']"));
        const sections = links
            .map(link => document.querySelector(link.getAttribute("href")))
            .filter(Boolean);

        if (!links.length || !sections.length || !("IntersectionObserver" in window)) {
            return;
        }

        const observer = new IntersectionObserver(entries => {
            const visible = entries
                .filter(entry => entry.isIntersecting)
                .sort((a, b) => b.intersectionRatio - a.intersectionRatio)[0];

            if (!visible) {
                return;
            }

            links.forEach(link => {
                const active = link.getAttribute("href") === "#" + visible.target.id;
                link.classList.toggle("is-active", active);
                if (active) {
                    link.setAttribute("aria-current", "location");
                } else {
                    link.removeAttribute("aria-current");
                }
            });
        }, { rootMargin: "-20% 0px -65%", threshold: [0, 0.15, 0.5] });

        sections.forEach(section => observer.observe(section));
    }

    function updateScore(data) {
        const zone = document.querySelector(".mc2-score-zone");
        if (!zone || data.home_score === null || data.away_score === null) {
            return;
        }

        let score = zone.querySelector(".mc2-score");
        if (!score) {
            score = document.createElement("div");
            score.className = "mc2-score mc-score";
            score.innerHTML = "<span></span><small>:</small><span></span>";
            zone.querySelector(".mc2-kickoff")?.replaceWith(score);
        }

        const numbers = score.querySelectorAll("span");
        if (numbers.length >= 2) {
            numbers[0].textContent = data.home_score;
            numbers[1].textContent = data.away_score;
        }
        score.classList.toggle("is-live", Boolean(data.is_live));
        score.setAttribute(
            "aria-label",
            `${getText("i18nScore", "Score")} ${data.home_score} : ${data.away_score}`
        );
    }

    function updateStatus(data) {
        const status = document.querySelector(".mc2-status");
        if (!status) {
            return;
        }

        const shortStatus = String(
            data.fixture_status_short || ""
        ).toUpperCase();

        const hasScore =
            data.home_score !== null &&
            data.away_score !== null;

        const isOrdinaryPrematch =
            shortStatus === "" ||
            shortStatus === "NS" ||
            shortStatus === "TBD";

        const shouldReveal =
            Boolean(data.is_live) ||
            hasScore ||
            !isOrdinaryPrematch;

        if (
            status.hasAttribute(
                "data-prekickoff-status-hidden"
            )
        ) {
            status.hidden = !shouldReveal;

            if (!shouldReveal) {
                return;
            }

            status.removeAttribute(
                "data-prekickoff-status-hidden"
            );
        }

        status.replaceChildren();

        status.classList.toggle(
            "is-live",
            Boolean(data.is_live)
        );

        if (data.is_live) {
            const dot = document.createElement("span");
            dot.className = "mc2-live-dot";
            dot.setAttribute(
                "aria-hidden",
                "true"
            );
            status.appendChild(dot);
        }

        status.appendChild(
            document.createTextNode(
                data.status_text || ""
            )
        );
    }

    function makeEventRow(event) {
        const row = document.createElement("article");
        row.className = `mc2-event mc-event-row ${event.side || "neutral"} is-${event.kind || "other"}`;

        const minute = document.createElement("time");
        minute.className = "mc2-event-minute mc-event-minute";
        minute.textContent = event.minute || "—";

        const icon = document.createElement("span");
        icon.className = "mc2-event-icon mc-event-icon";
        icon.setAttribute("aria-hidden", "true");
        icon.textContent = event.icon || "•";

        const copy = document.createElement("div");
        copy.className = "mc2-event-copy mc-event-copy";
        const title = document.createElement("strong");
        title.textContent =
            event.player ||
            event.team ||
            getText("i18nEvent", "Event");
        const description = document.createElement("span");
        const detail = [
            event.detail,
            event.assist
                ? `${getText("i18nAssist", "assist")}: ${event.assist}`
                : "",
            event.comments,
        ].filter(Boolean).join(" · ");
        description.textContent = detail;
        copy.append(title, description);

        const team = document.createElement("small");
        team.className = "mc2-event-team mc-event-team";
        team.textContent = event.team || "";
        const score = document.createElement("b");
        score.className = "mc2-event-score";
        score.textContent = event.goal_score || "";

        if (event.goal_score) {
            row.append(minute, icon, score, copy, team);
        } else {
            row.append(minute, icon, copy, team);
        }

        return row;
    }

    function makePeriodHeader(event) {
        const header = document.createElement("div");
        header.className = "mc2-period-break";

        const title = document.createElement("strong");
        title.textContent = event.period_header;

        header.appendChild(title);

        if (event.period_score !== undefined &&
            event.period_score !== null &&
            event.period_score !== "") {
            const score = document.createElement("b");
            score.textContent = String(event.period_score);
            header.appendChild(score);
        }

        return header;
    }

    function updateEvents(data) {
        const panel = document.querySelector('[data-mc-panel="events"]');
        if (!panel || !Array.isArray(data.events) || !data.events.length) {
            return;
        }

        panel.querySelector(".mc2-empty")?.remove();
        let timeline = panel.querySelector(".mc2-timeline");
        if (!timeline) {
            timeline = document.createElement("div");
            timeline.className = "mc2-timeline mc-timeline";
            panel.appendChild(timeline);
        }
        const nodes = [];

        for (const event of data.events) {
            if (event.period_header) {
                nodes.push(makePeriodHeader(event));
            }

            nodes.push(makeEventRow(event));
        }

        timeline.replaceChildren(...nodes);

        let badge = document.querySelector("[data-event-count]");
        const overviewLink = document.querySelector('.mc2-nav a[href="#overview"]');
        if (!badge && overviewLink) {
            badge = document.createElement("span");
            badge.dataset.eventCount = "";
            overviewLink.appendChild(badge);
        }
        if (badge) {
            badge.textContent = data.event_count;
        }
    }

    function updateStatistics(data) {
        // An empty/unavailable provider response is not a zero statistic.
        // Keep previously displayed values until real new data is available.
        if (!data.has_statistics || !Array.isArray(data.statistics) || !data.statistics.length) {
            return;
        }

        const section = document.querySelector("#statistics");
        if (!section) return;

        const wrap = document.createElement("div");
        wrap.className = "mc2-stats";

        for (const stat of data.statistics) {
            const item = document.createElement("div");
            item.className = "mc2-stat";
            const values = document.createElement("div");

            for (const [tag, value] of [
                ["strong", stat.home],
                ["span", stat.label],
                ["strong", stat.away],
            ]) {
                const element = document.createElement(tag);
                element.textContent = value ?? "—";
                values.appendChild(element);
            }

            item.appendChild(values);
            if (stat.home_share !== null && stat.home_share !== undefined) {
                const track = document.createElement("div");
                track.className = "mc2-stat-track";
                track.setAttribute("aria-hidden", "true");
                const home = document.createElement("i");
                const away = document.createElement("b");
                const width = value => String(
                    Math.max(0, Math.min(100, Number(value) || 0))
                ) + "%";
                home.style.width = width(stat.home_share);
                away.style.width = width(stat.away_share);
                track.append(home, away);
                item.appendChild(track);
            }

            wrap.appendChild(item);
        }

        const old = section.querySelector(".mc2-stats");
        if (old) {
            old.replaceWith(wrap);
        } else {
            section.querySelector(".mc2-empty")?.remove();
            section.appendChild(wrap);
        }
    }

    function updateLastUpdated(data) {
        const element = document.querySelector(".mc2-updated");
        if (!element || !data.last_updated) {
            return;
        }
        const date = new Date(data.last_updated);
        const page = getPage();
        const locale = page?.dataset?.language || undefined;

        element.textContent =
            getText("i18nUpdated", "Updated") +
            " " +
            date.toLocaleTimeString(locale, {
                hour: "2-digit",
                minute: "2-digit",
                second: "2-digit",
            });
    }

    function initPolling() {
        const page = getPage();
        const endpoint = page?.dataset.mcLiveEndpoint;
        if (!endpoint) {
            return;
        }

        let stopped = false;
        function schedule(delay) {
            if (!stopped) {
                window.setTimeout(poll, delay);
            }
        }

        async function poll() {
            if (stopped || document.hidden) {
                schedule(NON_LIVE_INTERVAL);
                return;
            }

            try {
                const response = await fetch(endpoint, {
                    headers: { Accept: "application/json" },
                    cache: "no-store",
                });
                if (!response.ok) {
                    throw new Error(`HTTP ${response.status}`);
                }
                const data = await response.json();
                updateScore(data);
                updateStatus(data);
                updateEvents(data);
                updateStatistics(data);
                updateLastUpdated(data);
                // A verified starting XI may arrive during prematch/LIVE.
                // Reuse server-rendered safe links, photos and formations.
                const lineupSection = document.querySelector("#lineups");
                if (lineupSection && (
                    (data.has_home_lineup === true
                        && lineupSection.dataset.homeLineup !== "1")
                    || (data.has_away_lineup === true
                        && lineupSection.dataset.awayLineup !== "1")
                )) {
                    window.location.reload();
                    return;
                }
                if (data.terminal) {
                    stopped = true;
                    return;
                }
                schedule(data.is_live ? LIVE_INTERVAL : NON_LIVE_INTERVAL);
            } catch (error) {
                console.warn("Magicscore live polling:", error);
                schedule(NON_LIVE_INTERVAL);
            }
        }

        poll();
    }

    function init() {
        initSectionNavigation();
        initPolling();
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", init);
    } else {
        init();
    }
})();

/* ==========================================================
   MAGICSCORE PASS 2 — KICKOFF COUNTDOWN
   ========================================================== */

(() => {
    const page = document.querySelector(".mc2-page");

    if (!page) {
        return;
    }

    const target = page.dataset.kickoffAt;

    if (!target) {
        return;
    }

    const kickoff = new Date(target);

    if (Number.isNaN(kickoff.getTime())) {
        return;
    }

    const language = (
        page.dataset.language || "ru"
    ).toLowerCase();

    const copy = language.startsWith("en")
        ? {
            prefix: "in",
            day: "d",
            hour: "h",
            minute: "m",
            now: "soon",
        }
        : language.startsWith("uk")
            ? {
                prefix: "через",
                day: "д",
                hour: "г",
                minute: "хв",
                now: "скоро",
            }
            : {
                prefix: "через",
                day: "д",
                hour: "ч",
                minute: "м",
                now: "скоро",
            };

    const render = () => {
        const node = document.querySelector(
            "[data-kickoff-countdown]"
        );

        if (!node) {
            return false;
        }

        const diff = kickoff.getTime() - Date.now();

        if (diff <= 0) {
            node.textContent = copy.now;
            return true;
        }

        const totalMinutes = Math.max(
            1,
            Math.ceil(diff / 60000)
        );

        const days = Math.floor(
            totalMinutes / 1440
        );

        const hours = Math.floor(
            (totalMinutes % 1440) / 60
        );

        const minutes = totalMinutes % 60;

        let value;

        if (days > 0) {
            value = `${days}${copy.day} ${hours}${copy.hour}`;
        } else if (hours > 0) {
            value = `${hours}${copy.hour} ${minutes}${copy.minute}`;
        } else {
            value = `${minutes}${copy.minute}`;
        }

        node.textContent = `${copy.prefix} ${value}`;

        return true;
    };

    if (!render()) {
        return;
    }

    const countdownTimer = window.setInterval(
        () => {
            if (!render()) {
                window.clearInterval(
                    countdownTimer
                );
            }
        },
        30000
    );
})();
