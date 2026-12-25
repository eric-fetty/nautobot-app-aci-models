(() => {
    "use strict";

    const root = document.getElementById("aci-wizard");
    const form = document.getElementById("aci-wizard-form");

    // A second submit would only report that the change is already saved.
    root?.querySelectorAll("form[data-submit-once]").forEach((item) => {
        item.addEventListener("submit", (event) => {
            if (!event.defaultPrevented) {
                window.setTimeout(() => item.querySelectorAll("[type=submit]").forEach((button) => (button.disabled = true)));
            }
        });
    });
    // Restore buttons when the browser returns to a cached copy of the page.
    window.addEventListener("pageshow", () => {
        root?.querySelectorAll("form[data-submit-once] [type=submit]").forEach((button) => (button.disabled = false));
    });

    const MODE_KEY = "nautobot_aci_models.wizard_mode";
    const readMode = () => {
        try {
            return window.localStorage.getItem(MODE_KEY) === "expert" ? "expert" : "guided";
        } catch {
            return "guided";
        }
    };

    if (!form) {
        if (root) {
            root.dataset.mode = readMode();
        }
        return;
    }

    const REVIEW = 4;
    const LAST_INPUT_STEP = 3;
    const field = (name) => form.querySelector(`#id_${name}`);
    const text = (name) => field(name).value.trim();
    const all = (selector) => [...root.querySelectorAll(selector)];
    const one = (selector) => root.querySelector(selector);
    const gatewayMode = () => form.querySelector("[name=gateway_mode]:checked").value;
    const bdName = () => text("bd_name") || (text("segment") && `bd-${text("segment")}`);
    const epgName = () => text("epg_name") || (text("segment") && `epg-${text("segment")}`);
    const gateways = () => text("gateways").split(/[\n,]/).map((line) => line.trim()).filter(Boolean);
    const selectedLabels = (name) => [...field(name).selectedOptions].filter((option) => option.value).map((option) => option.textContent.trim());

    let step = Number(root.dataset.step);
    let hasReview = Boolean(one('[data-step-panel="4"]'));
    let vlanRanges = null;

    // ----- Steps and modes -----

    const render = () => {
        const expert = root.dataset.mode === "expert";
        const reviewing = step === REVIEW;
        all("[data-step-panel]").forEach((panel) => {
            const number = Number(panel.dataset.stepPanel);
            panel.hidden = expert && !reviewing ? number === REVIEW : number !== step;
        });
        one("[data-form-actions]").hidden = reviewing;
        one("[data-wizard-back]").hidden = expert || step === 1;
        one("[data-wizard-next]").hidden = expert || step === LAST_INPUT_STEP;
        one("[data-wizard-preview]").hidden = !expert && step !== LAST_INPUT_STEP;
        all("[data-goto]").forEach((button) => {
            const number = Number(button.dataset.goto);
            button.toggleAttribute("aria-current", number === step);
            if (number === step) {
                button.setAttribute("aria-current", "step");
            }
            button.dataset.state = number < step ? "done" : "";
            button.disabled = number === REVIEW && !hasReview;
        });
        all("[data-wizard-mode]").forEach((button) => {
            const active = button.dataset.wizardMode === root.dataset.mode;
            button.classList.toggle("active", active);
            button.setAttribute("aria-pressed", String(active));
        });
    };

    const setMode = (mode) => {
        root.dataset.mode = mode;
        if (mode === "expert") {
            all("details[data-advanced]").forEach((details) => (details.open = true));
        }
        render();
    };

    const showError = (name, message) => {
        const box = one(`[data-field-error="${name}"]`);
        box.textContent = message;
        box.hidden = !message;
        field(name).setAttribute("aria-invalid", String(Boolean(message)));
    };

    const fieldProblem = (name) => {
        const input = field(name);
        if (input.disabled) {
            return ""; // Waiting for a fabric, which reports its own problem.
        }
        if (name === "gateways") {
            return gatewayMode() === "aci" && !gateways().length ? "Enter at least one gateway address." : "";
        }
        if (input.multiple) {
            return input.selectedOptions.length ? "" : "Choose at least one port.";
        }
        if (input.required && !input.value.trim() && !input.validity.badInput) {
            return input.tagName === "SELECT" ? "Choose an option." : "This field is required.";
        }
        if (name === "vid" && !input.validity.valid) {
            return "Enter a whole number from 1 to 4094.";
        }
        return "";
    };

    const stepIsValid = (number) => {
        const names = [...one(`[data-step-panel="${number}"]`).querySelectorAll("[data-field-error]")].map(
            (box) => box.dataset.fieldError,
        );
        const problems = names.filter((name) => {
            const problem = fieldProblem(name);
            showError(name, problem);
            return problem;
        });
        return problems;
    };

    const focusField = (name) => {
        const input = field(name);
        const target = input.classList.contains("select2-hidden-accessible")
            ? input.nextElementSibling?.querySelector(".select2-selection")
            : input;
        target?.focus();
    };

    const goTo = (target) => {
        // Moving forward past an unfinished step stops at that step.
        for (let number = 1; number < Math.min(target, REVIEW); number += 1) {
            const problems = number >= step || target === REVIEW ? stepIsValid(number) : [];
            if (problems.length) {
                step = number;
                render();
                focusField(problems[0]);
                return false;
            }
        }
        step = target;
        render();
        one(`[data-step-panel="${step}"]`)?.scrollIntoView({ block: "nearest" });
        return true;
    };

    // ----- Existing records -----

    const cache = new Map();
    const fetchJson = (url) => {
        if (!cache.has(url)) {
            const request = fetch(url, { headers: { Accept: "application/json" }, credentials: "same-origin" }).then((response) => {
                if (!response.ok) {
                    throw new Error(`HTTP ${response.status}`);
                }
                return response.json();
            });
            request.catch(() => cache.delete(url));
            cache.set(url, request);
        }
        return cache.get(url);
    };
    const list = (kind, filters) =>
        fetchJson(`${root.dataset[`${kind}Url`]}?${new URLSearchParams({ limit: 1000, exclude_m2m: true, ...filters })}`);
    const detail = (kind, id) => fetchJson(`${root.dataset[`${kind}Url`]}${encodeURIComponent(id)}/`);

    const suggest = (name, records) => {
        const id = `aci-${name}-options`;
        let options = document.getElementById(id);
        if (!options) {
            options = document.createElement("datalist");
            options.id = id;
            root.append(options);
            field(name).setAttribute("list", id);
        }
        options.replaceChildren(...records.map((record) => new Option("", record.name)));
    };

    // "existing", "new", or "" when it cannot be known.
    const states = { tenant: "", context: "", application: "", bd: "", epg: "" };
    const EMPTY = { results: [], next: null };
    const stateOf = (name, page) => {
        if (!name || !page) {
            return "";
        }
        if (page.results.some((record) => record.name === name)) {
            return "existing";
        }
        return page.next ? "" : "new";
    };

    let refreshId = 0;
    const refreshRecords = async () => {
        const current = (refreshId += 1);
        const fabric = field("fabric").value;
        let pages = {};
        try {
            if (fabric) {
                const tenants = await list("tenants", { fabric });
                const tenant = tenants.results.find((record) => record.name === text("tenant"));
                const [contexts, applications, bds] = tenant
                    ? await Promise.all(["contexts", "applications", "bridgeDomains"].map((kind) => list(kind, { tenant: tenant.id })))
                    : [EMPTY, EMPTY, EMPTY];
                const application = applications.results.find((record) => record.name === text("application"));
                const epgs = application ? await list("epgs", { application: application.id }) : EMPTY;
                pages = { tenants, contexts, applications, bds, epgs };
            }
        } catch {
            // Suggestions are optional: the review step checks every record on the server.
            pages = {};
        }
        if (current !== refreshId) {
            return;
        }
        suggest("tenant", pages.tenants?.results ?? []);
        suggest("context", pages.contexts?.results ?? []);
        suggest("application", pages.applications?.results ?? []);
        states.tenant = stateOf(text("tenant"), pages.tenants);
        states.context = stateOf(text("context"), pages.contexts);
        states.application = stateOf(text("application"), pages.applications);
        states.bd = stateOf(bdName(), pages.bds);
        states.epg = stateOf(epgName(), pages.epgs);
        renderSummary();
    };

    const refreshMissing = async () => {
        const fabric = field("fabric").value;
        // Without a fabric these lists would mix same-named choices from every fabric.
        ["domain", "paths"].forEach((name) => (field(name).disabled = !fabric));
        const checks = { domain: ["domains", { fabric, kind: "physical", limit: 1 }], paths: ["paths", { fabric, limit: 1 }] };
        for (const [name, [kind, filters]] of Object.entries(checks)) {
            const box = one(`[data-missing="${name}"]`);
            box.hidden = true;
            if (fabric) {
                try {
                    const page = await list(kind, filters);
                    box.hidden = page.results.length > 0 || fabric !== field("fabric").value;
                } catch {
                    box.hidden = true;
                }
                const link = box.querySelector("[data-add-link]");
                link.href = `${link.pathname}?${new URLSearchParams({ fabric })}`;
            }
        }
    };

    const refreshVlans = async () => {
        const domainId = field("domain").value;
        vlanRanges = null;
        if (domainId) {
            try {
                const domain = await detail("domains", domainId);
                if (domain.vlan_pool) {
                    const pool = await detail("pools", domain.vlan_pool.id);
                    const blocks = await list("blocks", { pool: pool.id });
                    const isStatic = (block) =>
                        (block.allocation === "inherit" ? pool.allocation : block.allocation) === "static";
                    if (domainId === field("domain").value) {
                        vlanRanges = { pool: pool.name, blocks: blocks.results.filter(isStatic) };
                    }
                }
            } catch {
                vlanRanges = null;
            }
        }
        renderVlanHint();
    };

    const renderVlanHint = () => {
        const hint = one("[data-vlan-hint]");
        const vid = Number(text("vid"));
        hint.hidden = !vlanRanges;
        if (!vlanRanges) {
            return;
        }
        const ranges = vlanRanges.blocks.map((block) => `${block.first}-${block.last}`).join(", ") || "none";
        const outside = vid && !vlanRanges.blocks.some((block) => block.first <= vid && vid <= block.last);
        hint.className = `small mt-4 ${outside ? "text-danger" : "text-secondary"}`;
        hint.textContent = outside
            ? `VLAN ${vid} is not in VLAN pool ${vlanRanges.pool}, which allows ${ranges}.`
            : `VLAN pool ${vlanRanges.pool} allows ${ranges}.`;
    };

    // ----- Summary -----

    const BADGES = { existing: ["Existing", "bg-secondary"], new: ["New", "bg-success"] };
    const paintBadge = (badge, state) => {
        const [label, color] = BADGES[state] ?? ["", ""];
        badge.className = `badge ${color}`;
        badge.textContent = label;
        badge.hidden = !label;
    };

    const node = (kind, name, { state = "", empty = "Not chosen", children = [] } = {}) => {
        const item = document.createElement("li");
        const kindLabel = document.createElement("span");
        kindLabel.className = "aci-tree-kind";
        kindLabel.textContent = kind;
        const nameLabel = document.createElement("span");
        nameLabel.className = name ? "aci-tree-name" : "aci-tree-name aci-tree-empty";
        nameLabel.textContent = name || empty;
        const badge = document.createElement("span");
        paintBadge(badge, name ? state : "");
        item.append(kindLabel, nameLabel, " ", badge);
        if (children.length) {
            const branch = document.createElement("ul");
            branch.append(...children);
            item.append(branch);
        }
        return item;
    };

    const renderSummary = () => {
        all("[data-record-state]").forEach((badge) => {
            const name = { bd: bdName, epg: epgName }[badge.dataset.recordState]?.() ?? text(badge.dataset.recordState);
            paintBadge(badge, name ? states[badge.dataset.recordState] : "");
        });
        field("bd_name").placeholder = text("segment") ? `bd-${text("segment")}` : "bd-<network name>";
        field("epg_name").placeholder = text("segment") ? `epg-${text("segment")}` : "epg-<network name>";

        const onAci = gatewayMode() === "aci";
        const gatewayText = onAci ? gateways().join(", ") : "Outside ACI";
        const ports = selectedLabels("paths");
        const vlan = text("vid") && `VLAN ${text("vid")}`;
        one("[data-summary]").replaceChildren(
            node("Fabric", selectedLabels("fabric")[0], {
                children: [
                    node("Tenant", text("tenant"), {
                        state: states.tenant,
                        empty: "Not named",
                        children: [
                            node("VRF", text("context"), {
                                state: states.context,
                                empty: "Not named",
                                children: [
                                    node("Bridge domain", bdName(), {
                                        state: states.bd,
                                        empty: "Not named",
                                        children: [node("Gateway", gatewayText, { empty: "No address yet" })],
                                    }),
                                ],
                            }),
                            node("Application profile", text("application"), {
                                state: states.application,
                                empty: "Not named",
                                children: [
                                    node("EPG (the servers)", epgName(), {
                                        state: states.epg,
                                        empty: "Not named",
                                        children: ports.length
                                            ? ports.map((port) => node(vlan || "VLAN not set", port))
                                            : [node(vlan || "VLAN not set", "", { empty: "No ports chosen" })],
                                    }),
                                ],
                            }),
                        ],
                    }),
                ],
            }),
        );
    };

    // ----- Events -----

    const discardReview = () => {
        // The reviewed change no longer matches the form, so it must not be saved.
        one('[data-step-panel="4"]')?.remove();
        hasReview = false;
        render();
    };

    let typing = 0;
    const onEdit = (name) => {
        discardReview();
        if (one(`[data-field-error="${name}"]`)) {
            showError(name, "");
        }
        one("[data-gateway-addresses]").hidden = gatewayMode() !== "aci";
        renderVlanHint();
        renderSummary();
        window.clearTimeout(typing);
        typing = window.setTimeout(refreshRecords, 250);
    };

    form.addEventListener("input", (event) => {
        if (event.target.name) {
            onEdit(event.target.name);
        }
    });
    // Select2 announces changes through jQuery only.
    window.jQuery(form).on("change", "select", (event) => {
        const { name } = event.target;
        if (name === "fabric") {
            ["domain", "paths"].forEach((child) => window.jQuery(field(child)).val(null).trigger("change"));
            refreshMissing();
        }
        if (name === "domain") {
            refreshVlans();
        }
        if (["domain", "paths"].includes(name) && event.target.value) {
            one(`[data-missing="${name}"]`).hidden = true; // It may have just been created inline.
        }
        onEdit(name);
    });

    form.noValidate = true;
    form.addEventListener(
        "submit",
        (event) => {
            const expert = root.dataset.mode === "expert";
            if (!expert && step < LAST_INPUT_STEP) {
                // Enter moves through the steps instead of skipping them.
                event.preventDefault();
                goTo(step + 1);
                return;
            }
            const invalid = [1, 2, 3].map((number) => [number, stepIsValid(number)]).find(([, problems]) => problems.length);
            if (invalid) {
                event.preventDefault();
                [step] = invalid;
                render();
                focusField(invalid[1][0]);
            }
        },
        true,
    );

    one("[data-wizard-next]").addEventListener("click", () => goTo(step + 1));
    one("[data-wizard-back]").addEventListener("click", () => goTo(step - 1));
    one("[data-wizard-edit]")?.addEventListener("click", () => goTo(1));
    all("[data-goto]").forEach((button) => button.addEventListener("click", () => goTo(Number(button.dataset.goto))));
    all("[data-wizard-mode]").forEach((button) =>
        button.addEventListener("click", () => {
            try {
                window.localStorage.setItem(MODE_KEY, button.dataset.wizardMode);
            } catch {
                // The choice still applies to this page.
            }
            setMode(button.dataset.wizardMode);
        }),
    );

    setMode(readMode());
    renderSummary();
    refreshRecords();
    refreshMissing();
    refreshVlans();
})();
