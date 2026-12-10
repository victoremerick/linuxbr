function readFolders(text) {
    try {
        const data = JSON.parse(text);
        if (!Array.isArray(data) || data.length > 24) return [];
        const assigned = new Set();
        return data.filter(folder => folder && typeof folder.name === "string" && folder.name.length <= 45
            && Array.isArray(folder.apps) && folder.apps.length <= 40).map(folder => ({
            name: folder.name,
            apps: folder.apps.filter(app => {
                if (typeof app !== "string" || !/^(?:applications:)?[A-Za-z0-9_.+-]{1,240}\.desktop$/.test(app) || assigned.has(app)) {
                    return false;
                }
                assigned.add(app);
                return true;
            })
        }));
    } catch (error) {
        return [];
    }
}

function assign(folders, app, destination) {
    return folders.map((folder, index) => ({
        name: folder.name,
        apps: index === destination ? [...folder.apps.filter(id => id !== app), app] : folder.apps.filter(id => id !== app)
    }));
}

function reorder(folders, folder, app, delta) {
    return folders.map((entry, index) => {
        const apps = entry.apps.slice();
        if (index === folder) {
            const current = apps.indexOf(app);
            const destination = current + delta;
            if (current >= 0 && destination >= 0 && destination < apps.length) {
                const item = apps.splice(current, 1)[0];
                apps.splice(destination, 0, item);
            }
        }
        return { name: entry.name, apps: apps };
    });
}
