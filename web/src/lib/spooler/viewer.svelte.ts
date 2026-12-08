// One picture viewer for the whole page (ImageViewer.svelte shows it): a
// picture opens in a dialog in the same tab, not a new one. Several pictures
// (a request's) can be stepped through.
export type Picture = { src: string; alt: string };

class Viewer {
	pictures = $state<Picture[]>([]);
	index = $state(0);

	open(pictures: Picture[], index = 0) {
		this.pictures = pictures;
		this.index = index;
	}
	close() {
		this.pictures = [];
	}
	step(by: number) {
		const n = this.pictures.length;
		if (n) this.index = (this.index + by + n) % n;
	}
}

export const viewer = new Viewer();
