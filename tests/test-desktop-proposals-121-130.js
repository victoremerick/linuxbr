"use strict";

const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const assert = require("node:assert/strict");

const base = path.resolve(__dirname, "../packages");
const script = fs.readFileSync(path.join(base, "linuxbr-system/files/usr/lib/linuxbr-system/desktop_panels.js"), "utf8");
const groupsSource = fs.readFileSync(path.join(base, "linuxbr-desktop/files/usr/share/plasma/plasmoids/org.kde.plasma.kickoff/contents/ui/linuxbrPinnedFolders.js"), "utf8");

let nextId = 1;
const screens = [{ x: 0, y: 0, width: 1920, height: 1080 }, { x: -1280, y: 0, width: 1280, height: 1024 }];
const bars = [];
class Panel {
    constructor() {
        this.id = nextId++;
        this.screen = 0;
        this.values = {};
        this.applets = [];
        bars.push(this);
    }
    widgets() { return this.applets; }
    widgetById(id) { return this.applets.find(item => item.id === id); }
    readConfig(key, fallback) { return this.values[key] ?? fallback; }
    writeConfig(key, value) { this.values[key] = value; }
    remove() { bars.splice(bars.indexOf(this), 1); }
    addWidget(type) {
        const widget = {
            id: nextId++, type, index: this.applets.length, values: {},
            get configKeys() { return Object.keys(this.values); },
            readConfig(key, fallback) { return this.values[key] ?? fallback; },
            writeConfig(key, value) { this.values[key] = value; },
            reloadConfig() {},
            remove: () => this.applets.splice(this.applets.indexOf(widget), 1),
        };
        this.applets.push(widget);
        return widget;
    }
}

function response(job = null, locked = false) {
    let reply;
    vm.runInNewContext(script, {
        linuxbrJob: job, locked, screenCount: screens.length, screenGeometry: id => screens[id],
        gridUnit: 20, panels: () => bars, Panel, panelById: id => bars.find(bar => bar.id === id),
        print: text => { reply = JSON.parse(text); },
    });
    return reply;
}

const primary = new Panel();
primary.addWidget("org.kde.plasma.kickoff");
const original = primary.addWidget("org.kde.plasma.icontasks");
original.writeConfig("launchers", ["applications:org.kde.dolphin.desktop"]);
primary.addWidget("org.kde.plasma.digitalclock");
let snapshot = response();
assert.equal(snapshot.panels.length, 1);
assert.equal(snapshot.screens.length, 2);
assert.equal(snapshot.panels[0].tasks[0].index, 1);
assert.deepEqual(response({ number: 0, geometry: [0, 0, 1920, 1080], mode: "off", previous: [] }),
                 { error: "A barra de tarefas mudou. Atualize a lista e confira a seleção." });

let job = { number: 0, geometry: snapshot.screens[0].geometry, previous: snapshot.panels, mode: "off", backup: [] };
assert.equal(response(job).applied, true);
assert.deepEqual(primary.applets.map(item => item.type), ["org.kde.plasma.kickoff", "org.kde.plasma.digitalclock"]);
snapshot = response();
job = { ...job, previous: snapshot.panels, mode: "screen",
        backup: [{ panel: primary.id, index: 1, type: original.type, values: original.values }] };
assert.equal(response(job).applied, true);
assert.equal(primary.applets.at(-1).values.showOnlyCurrentScreen, true);
assert.equal(primary.applets.at(-1).index, 1);
assert.deepEqual(primary.applets.at(-1).values.launchers, original.values.launchers);

snapshot = response();
job = { number: 1, geometry: snapshot.screens[1].geometry, previous: [], mode: "all",
        backup: [{panel: null, type: "org.kde.plasma.icontasks", values: {} }] };
assert.equal(response(job, true).error.includes("Desbloqueie"), true);
assert.equal(response(job).applied, true);
assert.equal(bars[1].screen, 1);
assert.equal(bars[1].values.linuxbrManagedTaskbar, true);
assert.equal(bars[1].applets[0].values.showOnlyCurrentScreen, false);
assert.equal(response({ ...job, previous: [response().panels[1]], mode: "off" }).applied, true);
assert.equal(bars.length, 1);
console.log("121 · duas telas, filtros por monitor, restauração de posição e atalhos, preservação do painel");

const scope = vm.createContext({});
vm.runInContext(groupsSource, scope);
const browser = "chromium.desktop";
const files = "org.kde.dolphin.desktop";
let folders = scope.readFolders(JSON.stringify([{ name: "Trabalho", apps: [browser, files] }, { name: "Pessoal", apps: [] }]));
folders = scope.reorder(folders, 0, files, -1);
assert.equal(folders[0].apps[0], files);
folders = scope.assign(folders, browser, 1);
assert.equal(folders[0].apps.length, 1);
assert.equal(folders[1].apps[0], browser);
folders = scope.assign(folders, browser, -1);
assert.equal(folders[1].apps.length, 0);
folders = scope.readFolders(JSON.stringify([{ name: "Projetos", apps: [files, files, "url;invalida"] }]));
assert.equal(folders[0].name, "Projetos");
assert.equal(folders[0].apps.length, 1);
console.log("123 · nome de pasta, ordenação, movimentação e descarte de entradas duplicadas ou inválidas");
