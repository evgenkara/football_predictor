import { getHealth } from "./api.js";
import { setApiStatus, setPageState } from "./ui.js";

async function initializeApp() {
    setPageState("empty");
    setApiStatus("checking", "Checking API");

    try {
        const health = await getHealth();
        if (health.status === "ok") {
            setApiStatus("online", "API online");
            return;
        }

        setApiStatus("degraded", "API degraded");
    } catch (error) {
        console.info("Magicscore API health check unavailable.", error);
        setApiStatus("offline", "API offline");
    }
}

initializeApp();
