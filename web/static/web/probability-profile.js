/* Progressive enhancement: fetch independent probabilities only on expansion. */
(() => {
    "use strict";

    const isProbabilities = (probabilities) =>
        probabilities &&
        ["H", "D", "A"].every((key) =>
            typeof probabilities[key] === "number" &&
            Number.isFinite(probabilities[key]) &&
            probabilities[key] >= 0 &&
            probabilities[key] <= 1
        );

    const percent = (value, language) =>
        new Intl.NumberFormat(language || "ru", {
            style: "percent",
            minimumFractionDigits: 1,
            maximumFractionDigits: 1,
        }).format(value);

    function showProfile(panel, payload) {
        const body = panel.querySelector("[data-probability-body]");
        const language = document.documentElement.lang || "ru";
        const model = payload.v091?.status === "READY"
            ? payload.v091?.probabilities
            : null;
        const market = payload.market?.status === "READY"
            ? payload.market?.markets?.["1X2"]
            : null;

        const modelVector = model ? {
            H: model.home, D: model.draw, A: model.away,
        } : null;
        // The market consensus API publishes outcome IDs HOME/DRAW/AWAY,
        // while the UI table uses H/D/A. Map explicitly; never substitute
        // the Magicscore model vector for missing bookmaker quotes.
        const marketVector = market?.probabilities ? {
            H: market.probabilities.HOME,
            D: market.probabilities.DRAW,
            A: market.probabilities.AWAY,
        } : null;
        const marketAvailable = isProbabilities(marketVector);
        const modelAvailable = isProbabilities(modelVector);

        body.replaceChildren();
        if (!marketAvailable) {
            const reason = payload.market?.reason;
            body.textContent = (reason === "NO_PREMATCH_ODDS"
                ? panel.dataset.noOddsLabel
                : reason === "AFTER_KICKOFF"
                    ? panel.dataset.afterKickoffLabel
                    : panel.dataset.notValidatedLabel || panel.dataset.unavailableLabel);
            return;
        }
        const table = document.createElement("table");
        table.className = "mc2-market-profile-table";
        const header = document.createElement("thead");
        const headRow = document.createElement("tr");
        [
            panel.dataset.outcomeLabel,
            panel.dataset.modelLabel,
            panel.dataset.marketLabel,
        ].forEach((label) => {
            const cell = document.createElement("th");
            cell.scope = "col";
            cell.textContent = label;
            headRow.appendChild(cell);
        });
        header.appendChild(headRow);
        table.appendChild(header);

        const tableBody = document.createElement("tbody");
        [["H", "1"], ["D", "X"], ["A", "2"]].forEach(([key, label]) => {
            const row = document.createElement("tr");
            const outcome = document.createElement("th");
            outcome.scope = "row";
            outcome.textContent = label;
            row.appendChild(outcome);

            const modelCell = document.createElement("td");
            modelCell.textContent = modelAvailable
                ? percent(modelVector[key], language) : "—";
            row.appendChild(modelCell);

            const marketCell = document.createElement("td");
            marketCell.className = "mc2-market-profile-market";
            marketCell.textContent = marketAvailable
                ? percent(marketVector[key], language) : "—";
            row.appendChild(marketCell);
            tableBody.appendChild(row);
        });
        table.appendChild(tableBody);
        body.appendChild(table);

        if (marketAvailable && Number.isInteger(market.bookmaker_count)) {
            const count = document.createElement("p");
            count.textContent = panel.dataset.bookmakersLabel +
                ": " + market.bookmaker_count;
            body.appendChild(count);
        } else if (!marketAvailable) {
            const unavailable = document.createElement("p");
            unavailable.textContent = panel.dataset.marketLabel +
                ": " + panel.dataset.unavailableLabel;
            body.appendChild(unavailable);
        }
    }

    for (const panel of document.querySelectorAll("[data-probability-profile]")) {
        let requested = false;

        panel.addEventListener("toggle", async () => {
            if (!panel.open || requested) return;
            requested = true;

            const body = panel.querySelector("[data-probability-body]");
            body.textContent = panel.dataset.loadingLabel;

            try {
                const response = await fetch(panel.dataset.endpoint, {
                    method: "GET",
                    credentials: "same-origin",
                    headers: { Accept: "application/json" },
                });
                if (!response.ok) throw new Error("HTTP " + response.status);
                const payload = await response.json();
                showProfile(panel, payload);
            } catch (_error) {
                body.textContent = panel.dataset.errorLabel;
                requested = false;
            }
        });
    }
})();
