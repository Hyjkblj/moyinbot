export function registerPlugins(plugins, registries) {
    const names = new Set();
    for (const plugin of plugins) {
        if (plugin.name.trim().length === 0)
            throw new TypeError('Plugin name cannot be empty');
        if (names.has(plugin.name))
            throw new Error(`Duplicate plugin name: ${plugin.name}`);
        names.add(plugin.name);
    }
    const context = {
        registerTool: (tool) => registries.tools.register(tool),
        addSystemPromptSection: (section) => registries.systemPrompt.add(section),
    };
    for (const plugin of plugins)
        plugin.register(context);
}
//# sourceMappingURL=register-plugins.js.map