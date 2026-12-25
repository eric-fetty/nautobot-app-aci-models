// Suggests keys, and gives inline forms the values already chosen on the page. Handlers sit on the document, because
// inline forms are added to the page and removed from it again.
(() => {
    if (window.aciRecordForm) return;
    window.aciRecordForm = true;

    const MODAL = "#embedded_action_modal";
    const PARAM = "data-query-param-";

    // Keep in step with make_slug_key() in intent/canonical.py, which the REST API and imports use.
    const slugify = (text, length) => {
        const trim = (value) => value.replace(/^[-_]+|[-_]+$/g, "");
        const ascii = text.replaceAll(".", "-").normalize("NFKD").replace(/[^\x00-\x7f]/g, "");
        const slug = ascii.toLowerCase().replace(/[^\w\s-]/g, "").replace(/[-\s]+/g, "-");
        return trim(trim(slug).slice(0, length));
    };

    const parseList = (json) => {
        try {
            return [JSON.parse(json)].flat();
        } catch {
            return [];
        }
    };

    const valuesOf = (field) =>
        (field?.multiple ? [...field.selectedOptions].map((option) => option.value) : [field?.value]).filter(Boolean);

    const findKey = (form) => form?.querySelector('input[name="key"][slug-source]');

    const suggestKey = (key) => {
        const names = key.getAttribute("slug-source").split(" ");
        const text = names.map((name) => key.form.elements[name]?.value ?? "").join(" ");
        key.value = slugify(text, Number(key.getAttribute("maxlength")) || 63);
        key.dataset.suggested = key.value;
    };

    // jQuery, because Select2 doesn't send native change events.
    $(document).on("input change", "form :input", ({ target }) => {
        const key = findKey(target.form);
        const isSource = key?.getAttribute("slug-source").split(" ").includes(target.name);
        // A key that someone typed stays, until they clear it.
        if (isSource && (!key.value || key.value === key.dataset.suggested)) suggestKey(key);
    });

    $(document).on("click", "button.reslugify", ({ currentTarget }) => {
        const key = findKey(currentTarget.closest("form"));
        if (key) suggestKey(key);
    });

    // What the picker offers right now, as filter names and values.
    const filtersOf = (picker) => {
        const params = [...picker.attributes].filter(({ name }) => name.startsWith(PARAM));
        const resolve = (item) =>
            String(item).startsWith("$") ? valuesOf(picker.form.elements[item.slice(1)]) : [item];
        return params
            .map(({ name, value }) => [name.slice(PARAM.length), parseList(value).flatMap(resolve)[0]])
            .filter(([name, value]) => value && name !== "exclude_m2m");
    };

    // Start an inline form or search from what is already chosen, such as the fabric.
    let searchFilters = [];
    document.addEventListener("htmx:configRequest", ({ detail }) => {
        const { elt, parameters } = detail;
        if (elt.id === "object_embedded_search_form") {
            // Filters that the search form shows can be changed there.
            searchFilters
                .filter(([name]) => !elt.elements[name])
                .forEach(([name, value]) => {
                    parameters[name] = value;
                });
            return;
        }
        const picker = elt.matches(`button[data-bs-target="${MODAL}"]`) && elt.closest("div")?.querySelector("select");
        if (!picker?.form) return;
        const [path, query] = elt.getAttribute("hx-get").split("?");
        const isSearch = path.includes("/search/");
        const filters = filtersOf(picker);
        searchFilters = isSearch ? filters : [];
        const shared = isSearch ? [] : parseList(picker.dataset.aciPrefill ?? "[]");
        const fixed = new URLSearchParams(query);
        [...shared.map((name) => [name, valuesOf(picker.form.elements[name])[0]]), ...filters]
            .filter(([name, value]) => value && !fixed.has(name))
            .forEach(([name, value]) => {
                parameters[name] = value;
            });
    });

    // Nautobot looks up "$fabric" on the page, even for a picker in an inline form that has a fabric of its own.
    const templates = new WeakMap();
    $(document).on("select2:opening", `${MODAL} select`, ({ target }) => {
        if (!templates.has(target)) {
            const params = [...target.attributes].filter(({ name }) => name.startsWith(PARAM));
            templates.set(target, new Map(params.map(({ name, value }) => [name, parseList(value)])));
        }
        templates.get(target).forEach((items, name) => {
            const values = items.flatMap((item) =>
                String(item).startsWith("$") ? valuesOf(target.form.elements[item.slice(1)]) : [item],
            );
            target.setAttribute(name, JSON.stringify(values));
        });
    });
})();
