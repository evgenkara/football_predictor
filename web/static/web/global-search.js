(() => {
    const trigger = document.querySelector(
        "[data-global-search-trigger]"
    );

    const overlay = document.querySelector(
        "[data-global-search]"
    );

    if (!trigger || !overlay) {
        return;
    }

    const closeButton = overlay.querySelector(
        "[data-global-search-close]"
    );

    const input = overlay.querySelector(
        "[data-global-search-input]"
    );

    const results = overlay.querySelector(
        "[data-global-search-results]"
    );

    const endpoint = overlay.dataset.endpoint;
    const language = overlay.dataset.language || undefined;

    function i18n(key, fallback) {
        return overlay.dataset[key] || fallback;
    }

    let timer = null;
    let controller = null;
    let previouslyFocused = null;

    const focusableSelector = [
        "a[href]",
        "button:not([disabled])",
        "input:not([disabled])",
        "select:not([disabled])",
        "textarea:not([disabled])",
        '[tabindex]:not([tabindex="-1"])',
    ].join(",");


    function escapeHtml(value) {
        return String(value ?? "")
            .replaceAll("&", "&amp;")
            .replaceAll("<", "&lt;")
            .replaceAll(">", "&gt;")
            .replaceAll('"', "&quot;")
            .replaceAll("'", "&#039;");
    }


    function teamInitial(team) {
        return String(team.name || "?")
            .trim()
            .slice(0, 1)
            .toUpperCase();
    }


    function openSearch() {
        previouslyFocused = document.activeElement;
        overlay.hidden = false;
        trigger.setAttribute("aria-expanded", "true");
        document.body.classList.add(
            "global-search-open"
        );

        setTimeout(
            () => input.focus(),
            20
        );
    }


    function closeSearch() {
        overlay.hidden = true;
        trigger.setAttribute("aria-expanded", "false");
        document.body.classList.remove(
            "global-search-open"
        );

        if (
            previouslyFocused
            && typeof previouslyFocused.focus === "function"
        ) {
            previouslyFocused.focus();
        }

        previouslyFocused = null;
    }


    function trapFocus(event) {
        if (event.key !== "Tab" || overlay.hidden) {
            return;
        }

        const focusable = Array.from(
            overlay.querySelectorAll(focusableSelector)
        ).filter((element) => element.offsetParent !== null);

        if (!focusable.length) {
            event.preventDefault();
            return;
        }

        const first = focusable[0];
        const last = focusable[focusable.length - 1];

        if (event.shiftKey && document.activeElement === first) {
            event.preventDefault();
            last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
            event.preventDefault();
            first.focus();
        }
    }


    function teamHtml(team) {
        const media = team.logo
            ? `
                <img
                    src="${escapeHtml(team.logo)}"
                    alt=""
                    data-team-logo
                >
                <span data-team-logo-fallback hidden>
                    ${escapeHtml(teamInitial(team))}
                </span>
              `
            : `
                <span data-team-logo-fallback>
                    ${escapeHtml(teamInitial(team))}
                </span>
              `;

        return `
            <a
                class="global-search-result"
                href="${escapeHtml(team.url)}"
            >
                <div class="global-search-result-logo">
                    ${media}
                </div>

                <div>
                    <strong>
                        ${escapeHtml(team.name)}
                    </strong>

                    <small>
                        ${escapeHtml(
                            team.country || i18n("i18nTeam", "Team")
                        )}
                    </small>
                </div>
            </a>
        `;
    }


    results.addEventListener(
        "error",
        (event) => {
            const image = event.target.closest(
                "[data-team-logo]"
            );

            if (!image || !results.contains(image)) {
                return;
            }

            image.hidden = true;

            const fallback = image.nextElementSibling;
            if (fallback) {
                fallback.hidden = false;
            }
        },
        true
    );


    function playerHtml(player) {
        const initial = teamInitial(player);
        const media = player.photo
            ? `
                <img src="${escapeHtml(player.photo)}" alt="" data-team-logo>
                <span data-team-logo-fallback hidden>${escapeHtml(initial)}</span>
              `
            : `
                <span data-team-logo-fallback>${escapeHtml(initial)}</span>
              `;

        return `
            <a class="global-search-result" href="${escapeHtml(player.url)}">
                <div class="global-search-result-logo">${media}</div>
                <div>
                    <strong>${escapeHtml(player.name)}</strong>
                    <small>${escapeHtml(
                        player.nationality || i18n("i18nPlayer", "Player")
                    )}</small>
                </div>
            </a>
        `;
    }


    function matchHtml(match) {
        const kickoff = new Date(
            match.kickoff
        );

        return `
            <a
                class="global-search-result"
                href="${escapeHtml(match.url)}"
            >
                <div class="global-search-result-match-icon">
                    ⚽
                </div>

                <div>
                    <strong>
                        ${escapeHtml(match.home)}
                        —
                        ${escapeHtml(match.away)}
                    </strong>

                    <small>
                        ${escapeHtml(match.tournament)}
                        ·
                        ${kickoff.toLocaleDateString(language)}
                    </small>
                </div>
            </a>
        `;
    }


    function render(data) {
        const parts = [];

        if (data.teams.length) {
            parts.push(`
                <div class="global-search-group-title">
                    ${escapeHtml(i18n("i18nTeams", "Teams"))}
                </div>
            `);

            parts.push(
                data.teams
                    .map(teamHtml)
                    .join("")
            );
        }

        if ((data.players || []).length) {
            parts.push(`
                <div class="global-search-group-title">
                    ${escapeHtml(i18n("i18nPlayers", "Players"))}
                </div>
            `);

            parts.push(data.players.map(playerHtml).join(""));
        }

        if (data.matches.length) {
            parts.push(`
                <div class="global-search-group-title">
                    ${escapeHtml(i18n("i18nMatches", "Matches"))}
                </div>
            `);

            parts.push(
                data.matches
                    .map(matchHtml)
                    .join("")
            );
        }

        if (!parts.length) {
            parts.push(`
                <div class="global-search-empty">
                    ${escapeHtml(i18n("i18nEmpty", "Nothing found"))}
                </div>
            `);
        }

        results.innerHTML = parts.join("");
    }


    async function search(query) {
        if (controller) {
            controller.abort();
        }

        controller = new AbortController();

        const url = new URL(
            endpoint,
            window.location.origin
        );

        url.searchParams.set(
            "q",
            query
        );

        try {
            const response = await fetch(
                url,
                {
                    signal:
                        controller.signal,
                    headers: {
                        "X-Requested-With":
                            "XMLHttpRequest",
                    },
                }
            );

            if (!response.ok) {
                throw new Error(
                    `HTTP ${response.status}`
                );
            }

            render(
                await response.json()
            );

        } catch (error) {
            if (
                error.name
                !== "AbortError"
            ) {
                results.innerHTML = `
                    <div class="global-search-empty">
                        ${escapeHtml(i18n("i18nError", "Search error"))}
                    </div>
                `;
            }
        }
    }


    input.addEventListener(
        "input",
        () => {
            const query = input.value.trim();

            clearTimeout(timer);

            if (query.length < 2) {
                results.innerHTML = `
                    <div class="global-search-empty">
                        ${escapeHtml(i18n("i18nMinChars", "Enter at least 2 characters"))}
                    </div>
                `;
                return;
            }

            timer = setTimeout(
                () => search(query),
                180
            );
        }
    );


    trigger.addEventListener(
        "click",
        openSearch
    );

    closeButton.addEventListener(
        "click",
        closeSearch
    );

    overlay.addEventListener(
        "click",
        (event) => {
            if (
                event.target
                === overlay
            ) {
                closeSearch();
            }
        }
    );

    document.addEventListener(
        "keydown",
        (event) => {
            if (
                event.key === "Escape"
                && !overlay.hidden
            ) {
                closeSearch();
                return;
            }

            trapFocus(event);
        }
    );
})();
