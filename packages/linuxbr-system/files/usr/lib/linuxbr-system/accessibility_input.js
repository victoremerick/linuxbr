(() => {
    const send = (event, value = "") => callDBus(linuxbr.destination, linuxbr.route, linuxbr.interface,
                                                "report", event, String(value));
    if (linuxbr.cursor) {
        let last = 0;
        let lastX = 0;
        let lastY = 0;
        const position = () => {
            const now = Date.now();
            const cursor = workspace.cursorPos;
            if (now < last + 22 && Math.abs(cursor.x - lastX) + Math.abs(cursor.y - lastY) < 2) return;
            last = now;
            lastX = cursor.x;
            lastY = cursor.y;
            send("cursor", cursor.x + "," + cursor.y);
        };
        workspace.cursorPosChanged.connect(position);
        position();
    }
    const shortcut = linuxbr.shortcut;
    const accepted = !shortcut || registerShortcut(linuxbr.action, shortcut.label, shortcut.keys, () => send("activate"));
    send("ready", String(accepted));
})();
