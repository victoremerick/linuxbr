(() => {
    const types = ["org.kde.plasma.icontasks", "org.kde.plasma.taskmanager"];
    const group = ["General"];

    function panelDetails(panel) {
        const tasks = panel.widgets().filter(widget => types.includes(widget.type)).map(widget => {
            widget.currentConfigGroup = group;
            const values = {};
            for (const key of widget.configKeys) {
                const value = widget.readConfig(key);
                if (value !== undefined && value !== null) values[key] = value;
            }
            return { id: widget.id, type: widget.type, index: widget.index, values: values };
        });
        panel.currentConfigGroup = group;
        const dedicated = String(panel.readConfig("linuxbrManagedTaskbar", false)) === "true";
        return { id: panel.id, screen: panel.screen, dedicated: dedicated, tasks: tasks };
    }

    function snapshot() {
        const screens = [];
        for (let number = 0; number < screenCount; number++) {
            const geometry = screenGeometry(number);
            if (geometry.width > 0 && geometry.height > 0) {
                screens.push({ number: number, geometry: [geometry.x, geometry.y, geometry.width, geometry.height] });
            }
        }
        return { screens: screens, panels: panels().map(panelDetails), locked: locked };
    }

    function apply(config, state) {
        if (state.locked) return { error: "Desbloqueie os componentes do Plasma para configurar a barra de tarefas." };
        const screen = state.screens.find(item => item.number === config.number);
        if (!screen || JSON.stringify(screen.geometry) !== JSON.stringify(config.geometry)) {
            return { error: "A configuração de monitores mudou. Atualize a lista e confira a seleção." };
        }
        const current = state.panels.filter(panel => panel.screen === screen.number);
        if (JSON.stringify(current) !== JSON.stringify(config.previous)) {
            return { error: "A barra de tarefas mudou. Atualize a lista e confira a seleção." };
        }
        if (config.mode === "off") {
            for (const item of current) {
                const panel = panelById(item.id);
                if (item.dedicated && item.tasks.length && panel.widgets().length === item.tasks.length) {
                    panel.remove();
                } else {
                    for (const task of item.tasks) {
                        panel.widgetById(task.id).remove();
                    }
                }
            }
        } else {
            const items = [];
            for (const item of current) {
                for (const widget of panelById(item.id).widgets()) {
                    if (types.includes(widget.type)) items.push(widget);
                }
            }
            if (items.length) {
                for (const task of items) {
                    task.currentConfigGroup = group;
                    task.writeConfig("showOnlyCurrentScreen", config.mode === "screen");
                    task.reloadConfig();
                }
            } else {
                let fallback = current[0];
                for (const item of config.backup) {
                    let panel = current.some(candidate => candidate.id === item.panel) ? panelById(item.panel)
                        : fallback ? panelById(fallback.id) : null;
                    if (!panel) {
                        panel = new Panel;
                        panel.screen = screen.number;
                        panel.location = "bottom";
                        panel.floating = false;
                        panel.height = 2 * Math.ceil(gridUnit * 2.5 / 2);
                        panel.lengthMode = "fill";
                        panel.currentConfigGroup = group;
                        panel.writeConfig("linuxbrManagedTaskbar", true);
                        fallback = {id: panel.id};
                    }
                    const task = panel.addWidget(types.includes(item.type) ? item.type : types[0]);
                    if (item.panel === panel.id && Number.isInteger(item.index) && item.index >= 0) {
                        task.index = Math.min(item.index, panel.widgets().length - 1);
                    }
                    task.currentConfigGroup = group;
                    for (const key of Object.keys(item.values)) {
                        if (/^[A-Za-z][A-Za-z0-9]{0,80}$/.test(key) && item.values[key] !== null) {
                            task.writeConfig(key, item.values[key]);
                        }
                    }
                    task.writeConfig("showOnlyCurrentScreen", config.mode === "screen");
                    task.reloadConfig();
                }
            }
        }
        return { applied: true };
    }

    const state = snapshot();
    print(JSON.stringify(linuxbrJob ? apply(linuxbrJob, state) : state));
})();
