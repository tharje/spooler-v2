// One picture viewer for the whole page (ImageViewer.svelte shows it): a
// picture opens in a dialog in the same tab, not a new one. Several pictures
// (a request's) can be stepped through.
import type { QueueJob } from './types';

export type Picture = { src: string; alt: string };

class Viewer {
	pictures = $state<Picture[]>([]);
	index = $state(0);
	// A queue job's picture also shows what the job is, and how to start it.
	job = $state<QueueJob | null>(null);

	open(pictures: Picture[], index = 0, job: QueueJob | null = null) {
		this.pictures = pictures;
		this.index = index;
		this.job = job;
	}
	close() {
		this.pictures = [];
		this.job = null;
	}
	step(by: number) {
		const n = this.pictures.length;
		if (n) this.index = (this.index + by + n) % n;
	}
}

export const viewer = new Viewer();
