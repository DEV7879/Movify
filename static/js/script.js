"use strict";

for (const image of document.querySelectorAll(".poster img")) {
    const showPlaceholder = () => { image.hidden = true; };
    image.addEventListener("error", showPlaceholder);
    if (image.complete && image.naturalWidth === 0) {
        showPlaceholder();
    }
}

for (const fieldset of document.querySelectorAll("fieldset[data-limit]")) {
    const limit = Number(fieldset.dataset.limit);
    const boxes = Array.from(fieldset.querySelectorAll("input[type=checkbox]"));
    function updateChoices() {
        const full = boxes.filter(box => box.checked).length >= limit;
        for (const box of boxes) {
            box.disabled = full && !box.checked;
        }
    }
    fieldset.addEventListener("change", updateChoices);
    updateChoices();
}

for (const [index, input] of [...document.querySelectorAll("input[data-titles]")].entries()) {
    const list = document.createElement("datalist");
    list.id = "movie-suggestions-" + index;
    input.setAttribute("list", list.id);
    input.after(list);
    let timer;
    let pending;
    input.addEventListener("input", () => {
        clearTimeout(timer);
        pending?.abort();
        list.replaceChildren();
        const query = input.value.trim();
        if (query.length < 2) return;
        timer = setTimeout(async () => {
            pending = new AbortController();
            try {
                const response = await fetch(input.dataset.endpoint || "/api/titles?q=" + encodeURIComponent(query), {signal: pending.signal});
                if (!response.ok) return;
                const movies = await response.json();
                if (input.value.trim() !== query) return;
                for (const movie of movies) {
                    const option = document.createElement("option");
                    option.value = input.hasAttribute("data-with-id") ? movie.title + " [" + movie.id + "]" : movie.title;
                    option.label = movie.title + " (" + movie.year + ")";
                    list.append(option);
                }
            } catch { /* Manual title entry also works without suggestions. */ }
        }, 180);
    });
}
const decadeSelect = document.querySelector('select[name="decade"]');
if (decadeSelect) {
    const container = decadeSelect.closest("label");
    const range = document.createElement("input");
    range.type = "range";
    const decades = [...decadeSelect.options].map(option => option.value);
    range.min = "0";
    range.max = String(decades.length - 1);
    range.value = String(decadeSelect.selectedIndex);
    const value = document.createElement("output");
    const update = () => {
        decadeSelect.selectedIndex = Number(range.value);
        value.textContent = decadeSelect.value ? decadeSelect.value + "s" : "All decades";
        range.setAttribute("aria-valuetext", value.textContent);
    };
    decadeSelect.hidden = true;
    range.setAttribute("aria-label", "Release decade");
    container.append(range, value);
    range.addEventListener("input", update);
    update();
}
