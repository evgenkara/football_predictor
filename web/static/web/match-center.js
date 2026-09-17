(function () {
    "use strict";

    const LIVE_INTERVAL = 15000;
    const NON_LIVE_INTERVAL = 30000;

    function initTabs() {
        const tabs = Array.from(
            document.querySelectorAll(
                "[data-mc-tab]"
            )
        );

        const panels = Array.from(
            document.querySelectorAll(
                "[data-mc-panel]"
            )
        );

        if (!tabs.length || !panels.length) {
            return;
        }

        function openTab(name) {
            tabs.forEach(tab => {
                tab.classList.toggle(
                    "is-active",
                    tab.dataset.mcTab === name
                );
            });

            panels.forEach(panel => {
                panel.hidden =
                    panel.dataset.mcPanel !== name;
            });
        }

        tabs.forEach(tab => {
            tab.addEventListener(
                "click",
                () => openTab(
                    tab.dataset.mcTab
                )
            );
        });

        document
            .querySelectorAll(
                "[data-mc-open-tab]"
            )
            .forEach(button => {
                button.addEventListener(
                    "click",
                    () => {
                        openTab(
                            button.dataset.mcOpenTab
                        );

                        document
                            .querySelector(
                                ".mc-tabs"
                            )
                            ?.scrollIntoView({
                                behavior: "smooth",
                                block: "start",
                            });
                    }
                );
            });
    }


    function updateScore(data) {
        const zone = document.querySelector(
            ".mc-score-zone"
        );

        if (!zone) {
            return;
        }

        let score = zone.querySelector(
            ".mc-score"
        );

        const vs = zone.querySelector(
            ".mc-vs"
        );

        if (
            data.home_score !== null
            && data.away_score !== null
        ) {
            if (!score) {
                score = document.createElement(
                    "div"
                );

                score.className =
                    "mc-score";

                score.innerHTML =
                    "<span></span>" +
                    "<small>:</small>" +
                    "<span></span>";

                if (vs) {
                    vs.replaceWith(score);
                } else {
                    zone.prepend(score);
                }
            }

            const numbers =
                score.querySelectorAll(
                    "span"
                );

            if (numbers.length >= 2) {
                numbers[0].textContent =
                    data.home_score;

                numbers[1].textContent =
                    data.away_score;
            }

            score.classList.toggle(
                "is-live",
                Boolean(data.is_live)
            );
        }
    }


    function updateStatus(data) {
        const status = document.querySelector(
            ".mc-status"
        );

        if (!status) {
            return;
        }

        status.replaceChildren();

        status.classList.toggle(
            "is-live",
            Boolean(data.is_live)
        );

        if (data.is_live) {
            const dot =
                document.createElement(
                    "span"
                );

            dot.className =
                "mc-live-dot";

            status.appendChild(dot);
        }

        status.appendChild(
            document.createTextNode(
                data.status_text || ""
            )
        );
    }


    function makeEventRow(event) {
        const row =
            document.createElement("div");

        row.className =
            "mc-event-row " +
            (event.side || "neutral");


        const minute =
            document.createElement("span");

        minute.className =
            "mc-event-minute";

        minute.textContent =
            event.minute || "—";


        const icon =
            document.createElement("span");

        icon.className =
            "mc-event-icon";

        icon.textContent =
            event.icon || "•";


        const copy =
            document.createElement("div");

        copy.className =
            "mc-event-copy";


        const title =
            document.createElement("strong");

        title.textContent =
            event.player
            || event.team
            || "Событие";


        const description =
            document.createElement("span");

        let detail =
            event.detail || "";

        if (event.assist) {
            detail +=
                (detail ? " · " : "")
                + "ассист: "
                + event.assist;
        }

        if (event.comments) {
            detail +=
                (detail ? " · " : "")
                + event.comments;
        }

        description.textContent =
            detail;


        copy.append(
            title,
            description
        );


        const team =
            document.createElement("small");

        team.className =
            "mc-event-team";

        team.textContent =
            event.team || "";


        row.append(
            minute,
            icon,
            copy,
            team
        );

        return row;
    }


    function updateEvents(data) {
        const panel =
            document.querySelector(
                '[data-mc-panel="events"]'
            );

        if (!panel) {
            return;
        }

        let timeline =
            panel.querySelector(
                ".mc-timeline"
            );

        const empty =
            panel.querySelector(
                ".mc-empty"
            );

        if (
            !data.events
            || !data.events.length
        ) {
            return;
        }

        if (empty) {
            empty.remove();
        }

        if (!timeline) {
            timeline =
                document.createElement(
                    "div"
                );

            timeline.className =
                "mc-timeline";

            panel.appendChild(
                timeline
            );
        }

        timeline.replaceChildren();

        data.events.forEach(event => {
            timeline.appendChild(
                makeEventRow(event)
            );
        });


        const eventsTab =
            document.querySelector(
                '[data-mc-tab="events"]'
            );

        if (eventsTab) {
            let badge =
                eventsTab.querySelector(
                    "span"
                );

            if (!badge) {
                badge =
                    document.createElement(
                        "span"
                    );

                eventsTab.appendChild(
                    badge
                );
            }

            badge.textContent =
                data.event_count;
        }
    }


    function updateLastUpdated(data) {
        if (!data.last_updated) {
            return;
        }

        const element =
            document.querySelector(
                ".mc-updated"
            );

        if (!element) {
            return;
        }

        const date =
            new Date(
                data.last_updated
            );

        element.textContent =
            "Данные обновлены: "
            + date.toLocaleTimeString(
                [],
                {
                    hour: "2-digit",
                    minute: "2-digit",
                    second: "2-digit",
                }
            );
    }


    function initPolling() {
        const page =
            document.querySelector(
                ".mc-page"
            );

        if (!page) {
            return;
        }

        const endpoint =
            page.dataset.mcLiveEndpoint;

        if (!endpoint) {
            return;
        }

        let stopped = false;

        async function poll() {
            if (
                stopped
                || document.hidden
            ) {
                schedule(
                    NON_LIVE_INTERVAL
                );

                return;
            }

            try {
                const response =
                    await fetch(
                        endpoint,
                        {
                            headers: {
                                "Accept":
                                    "application/json",
                            },
                            cache: "no-store",
                        }
                    );

                if (!response.ok) {
                    throw new Error(
                        "HTTP "
                        + response.status
                    );
                }

                const data =
                    await response.json();

                updateScore(data);
                updateStatus(data);
                updateEvents(data);
                updateLastUpdated(data);

                if (data.terminal) {
                    stopped = true;
                    return;
                }

                schedule(
                    data.is_live
                        ? LIVE_INTERVAL
                        : NON_LIVE_INTERVAL
                );

            } catch (error) {
                console.warn(
                    "MagicScore live polling:",
                    error
                );

                schedule(
                    NON_LIVE_INTERVAL
                );
            }
        }

        function schedule(delay) {
            if (!stopped) {
                window.setTimeout(
                    poll,
                    delay
                );
            }
        }

        /*
         * First refresh immediately.
         */
        poll();
    }


    function init() {
        initTabs();
        initPolling();
    }


    if (
        document.readyState
        === "loading"
    ) {
        document.addEventListener(
            "DOMContentLoaded",
            init
        );
    } else {
        init();
    }
})();
