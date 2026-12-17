import type { Config } from '@docusaurus/types';
import type * as Preset from '@docusaurus/preset-classic';
import { themes as prismThemes } from 'prism-react-renderer';

// The guide describes the line it is built from. It lives on v3 and is
// published by the website repository (spooler-v2/spooler-v2.github.io) at
// /guide/; see guide/README.md.
const config: Config = {
	title: 'Spooler guide',
	tagline: 'How every part of Spooler works',
	favicon: 'img/icon.svg',
	url: 'https://spooler-v2.github.io',
	baseUrl: '/guide/',
	organizationName: 'spooler-v2',
	projectName: 'spooler-v2',
	trailingSlash: true,
	onBrokenLinks: 'throw',
	onBrokenAnchors: 'throw',
	markdown: {
		// .md files are plain Markdown (no JSX), so `{` and `<` in API examples need no escaping.
		format: 'detect',
		hooks: { onBrokenMarkdownLinks: 'throw' }
	},
	i18n: { defaultLocale: 'en', locales: ['en'] },
	presets: [
		[
			'classic',
			{
				docs: {
					routeBasePath: '/',
					sidebarPath: './sidebars.ts',
					editUrl: 'https://github.com/spooler-v2/spooler-v2/edit/v3/guide/'
				},
				blog: false,
				theme: { customCss: './src/css/custom.css' }
			} satisfies Preset.Options
		]
	],
	themes: [
		[
			'@easyops-cn/docusaurus-search-local',
			{ hashed: true, docsRouteBasePath: '/', indexBlog: false, highlightSearchTermsOnTargetPage: true }
		]
	],
	themeConfig: {
		colorMode: { respectPrefersColorScheme: true },
		announcementBar: {
			id: 'v3-preview',
			content:
				'This guide describes Spooler 3, which is not released yet. For 2.5, see the <a href="https://github.com/spooler-v2/spooler-v2#readme">README</a>.',
			isCloseable: false
		},
		navbar: {
			title: 'Spooler',
			logo: { alt: '', src: 'img/icon.svg', href: 'https://spooler-v2.github.io/', target: '_self' },
			items: [
				{ type: 'docSidebar', sidebarId: 'guide', position: 'left', label: 'Guide' },
				{ href: 'https://spooler-v2.github.io/spooler/', label: 'Spooler', position: 'left', target: '_self' },
				{ href: 'https://spooler-v2.github.io/spooler-v2/demo/', label: 'Demo', position: 'right' },
				{ href: 'https://github.com/spooler-v2/spooler-v2', label: 'GitHub', position: 'right' }
			]
		},
		footer: {
			style: 'light',
			copyright:
				'Free software under the AGPL-3.0. Not affiliated with or endorsed by ELEGOO, Prusa Research or the Klipper/Moonraker projects.'
		},
		prism: { theme: prismThemes.github, darkTheme: prismThemes.dracula, additionalLanguages: ['bash', 'toml', 'json', 'yaml'] }
	} satisfies Preset.ThemeConfig
};

export default config;
