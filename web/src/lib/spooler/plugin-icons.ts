// The icons a plugin may name (plugins/ui.py ICONS), drawn with Spooler's own set.
import {
	Activity, Bell, Bug, Camera, Check, CircleAlert, Clock, Cog, Droplet, ExternalLink, FileText, Film, Flame,
	FolderOpen, Gauge, Image, Info, Layers, Lightbulb, Link, Minus, Package, Pause, Play, Plug, Power, RefreshCw,
	Search, Shield, SlidersHorizontal, Sparkles, Square, Thermometer, Timer, Trash2, TriangleAlert, Upload, Video,
	Wind, Wrench, Zap
} from '@lucide/svelte';
import type { Component } from 'svelte';
import type { ICONS } from './plugin-ui';

export const PLUGIN_ICONS: Record<(typeof ICONS)[number], Component> = {
	activity: Activity, bell: Bell, bug: Bug, camera: Camera, check: Check, 'circle-alert': CircleAlert,
	clock: Clock, cog: Cog, droplet: Droplet, 'external-link': ExternalLink, 'file-text': FileText, film: Film,
	flame: Flame, 'folder-open': FolderOpen, gauge: Gauge, image: Image, info: Info, layers: Layers,
	lightbulb: Lightbulb, link: Link, minus: Minus, package: Package, pause: Pause, play: Play, plug: Plug,
	power: Power, 'refresh-cw': RefreshCw, search: Search, shield: Shield, 'sliders-horizontal': SlidersHorizontal,
	sparkles: Sparkles, square: Square, thermometer: Thermometer, timer: Timer, 'trash-2': Trash2,
	'triangle-alert': TriangleAlert, upload: Upload, video: Video, wind: Wind, wrench: Wrench, zap: Zap
};

export const pluginIcon = (name: string | undefined): Component | null =>
	name ? ((PLUGIN_ICONS as Record<string, Component>)[name] ?? null) : null;
