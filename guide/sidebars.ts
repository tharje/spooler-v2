import type { SidebarsConfig } from '@docusaurus/plugin-content-docs';

// The sections follow #337: one page per part of Spooler, in the order a new
// user meets them. A section that outgrows one page becomes a folder.
const sidebars: SidebarsConfig = {
	guide: [
		'index',
		'getting-started',
		'install-platforms',
		'printers',
		'printing',
		'spools',
		'camera',
		'notifications',
		'users',
		'slicers',
		'integrations',
		'api',
		'plugins',
		'history',
		'backup'
	]
};

export default sidebars;
