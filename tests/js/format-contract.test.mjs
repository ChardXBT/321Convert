"use strict";

import assert from "node:assert/strict";
import test from "node:test";

import {addFile, createHarness, tick} from "./dom-stub.mjs";

const CONTRACT_REGISTRY = {
    max_upload_mb: 25,
    accept: ".png,.jpg,.pdf,.xlsx,.txt",
    families: [
        {
            id: "image",
            label: "Image",
            extensions: ["png", "jpg"],
            outputs: [
                {ext: "jpg", label: "JPG"},
                {ext: "png", label: "PNG"},
                {ext: "webp", label: "WebP"},
                {ext: "avif", label: "AVIF"},
                {ext: "heic", label: "HEIC"},
                {ext: "txt", label: "TXT"},
            ],
            options: ["quality", "max_dimension"],
        },
        {
            id: "pdf",
            label: "PDF",
            extensions: ["pdf"],
            outputs: [
                {ext: "jpg", label: "JPG"},
                {ext: "docx", label: "DOCX"},
            ],
            options: ["quality"],
        },
        {
            id: "spreadsheet",
            label: "Spreadsheet",
            extensions: ["xlsx"],
            outputs: [
                {ext: "csv", label: "CSV"},
                {ext: "pdf", label: "PDF"},
            ],
            options: ["sheet_name"],
        },
        {
            id: "text",
            label: "Plain text",
            extensions: ["txt"],
            outputs: [
                {ext: "html", label: "HTML"},
                {ext: "pdf", label: "PDF"},
            ],
            options: ["title"],
        },
    ],
    options: {
        quality: {
            label: "Quality",
            type: "int",
            default: 82,
            minimum: 1,
            maximum: 100,
            max_length: null,
            help: "Higher keeps more detail and makes a larger file.",
            outputs: ["jpg", "webp", "avif", "heic"],
            families: null,
        },
        max_dimension: {
            label: "Maximum dimension",
            type: "int",
            default: null,
            minimum: 16,
            maximum: 10000,
            max_length: null,
            help: "Shrink so the longest side is at most this many pixels. Never enlarges.",
            outputs: null,
            families: ["image"],
        },
        sheet_name: {
            label: "Sheet name",
            type: "str",
            default: null,
            minimum: null,
            maximum: null,
            max_length: 100,
            help: "Name of a single sheet; leave empty for the default.",
            outputs: null,
            families: ["spreadsheet"],
        },
        title: {
            label: "Document title",
            type: "str",
            default: null,
            minimum: null,
            maximum: null,
            max_length: 120,
            help: "Title used for the generated page.",
            outputs: ["html"],
            families: ["text", "markdown"],
        },
    },
};

const file = (name) => ({name, size: 10, lastModified: 1});

const fillAllOptions = (elements) => {
    elements.optQuality.value = "37";
    elements.optMaxDimension.value = "16";
    elements.optSheetName.value = "Second";
    elements.optTitle.value = "Contract";
};

const submittedFields = (filename, target) => {
    const {elements, xhrs} = createHarness({registry: CONTRACT_REGISTRY});
    addFile(elements, file(filename));
    const row = elements.fileList.children[0];
    const select = row.querySelector("select");
    select.value = target;
    select.dispatch("change", {});
    fillAllOptions(elements);
    elements.convertAll.dispatch("click", {});
    assert.equal(xhrs.length, 1);
    return xhrs[0].data.fields;
};

const assertSubmission = (filename, target, expectedOptions) => {
    const fields = submittedFields(filename, target);
    assert.equal(fields.target, target);
    assert.deepEqual(
        Object.keys(fields).sort(),
        ["file", "target", ...Object.keys(expectedOptions)].sort(),
    );
    Object.entries(expectedOptions).forEach(([key, value]) => assert.equal(fields[key], value));
};

test("the web target select contains exactly the registry destinations", () => {
    const {elements} = createHarness({registry: CONTRACT_REGISTRY});
    addFile(elements, file("photo.png"));
    const select = elements.fileList.children[0].querySelector("select");
    assert.deepEqual(
        select.children.map((option) => option.value),
        CONTRACT_REGISTRY.families[0].outputs.map((output) => output.ext),
    );
    assert.equal(select.children.some((option) => option.value === "exe"), false);
});

test("the web submits exactly the options applicable to each family and target", () => {
    assertSubmission("photo.png", "jpg", {quality: "37", max_dimension: "16"});
    assertSubmission("photo.png", "png", {max_dimension: "16"});
    assertSubmission("photo.png", "txt", {max_dimension: "16"});
    assertSubmission("scan.pdf", "jpg", {quality: "37"});
    assertSubmission("book.xlsx", "csv", {sheet_name: "Second"});
    assertSubmission("note.txt", "html", {title: "Contract"});
    assertSubmission("note.txt", "pdf", {});
});

test("extensionless hidden and plain filenames match the API error and never enter the queue", () => {
    for (const name of [".png", "noext", "photo."]) {
        const {elements, xhrs} = createHarness({registry: CONTRACT_REGISTRY});
        addFile(elements, file(name));
        const row = elements.fileList.children[0];
        assert.equal(row.dataset.status, "unsupported", name);
        assert.equal(row.querySelector(".file-error").textContent, "The file has no extension.");
        elements.convertAll.dispatch("click", {});
        assert.equal(xhrs.length, 0, name);
    }
});

test("unsupported extensions match the API error and never enter the queue", () => {
    const {elements, xhrs} = createHarness({registry: CONTRACT_REGISTRY});
    addFile(elements, file("tool.EXE"));
    const row = elements.fileList.children[0];
    assert.equal(row.dataset.status, "unsupported");
    assert.equal(
        row.querySelector(".file-error").textContent,
        "Files of type .exe are not supported.",
    );
    elements.convertAll.dispatch("click", {});
    assert.equal(xhrs.length, 0);
});

test("dot-leading names with a later suffix remain convertible like pathlib suffixes", () => {
    for (const name of [".tar.png", "..png", "x..png"]) {
        const {elements} = createHarness({registry: CONTRACT_REGISTRY});
        addFile(elements, file(name));
        const row = elements.fileList.children[0];
        assert.equal(row.dataset.status, "ready", name);
        assert.equal(row.querySelector("select").value, "jpg", name);
    }
});

test("the web download name comes from Content-Disposition, including a worker zip result", async () => {
    const cases = [
        [
            "attachment; filename=\"multi page.zip\"; filename*=UTF-8''multi%20page.zip",
            "multi page.zip",
        ],
        [
            "attachment; filename=\"Resume 2024.jpg\"; filename*=UTF-8''R%C3%A9sum%C3%A9%202024.jpg",
            "Résumé 2024.jpg",
        ],
    ];
    for (const [header, expected] of cases) {
        const {elements, xhrs} = createHarness({registry: CONTRACT_REGISTRY});
        addFile(elements, file("source.png"));
        elements.convertAll.dispatch("click", {});
        const xhr = xhrs[0];
        xhr.getResponseHeader = (name) => (name.toLowerCase() === "content-disposition" ? header : null);
        xhr.status = 200;
        xhr.response = {text: async () => ""};
        xhr.onload?.();
        await tick();
        const link = elements.fileList.children[0].querySelector("a.download-button");
        assert.equal(link.getAttribute("download"), expected);
    }
});
