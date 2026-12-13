/** The narrowest a printer card may get in the page grid: fewer, roomier cards rather than
 *  squeezed ones. From four printers on, a wide screen fits three columns. */
export function gridMin(printers: number): 420 | 560 {
	return printers >= 4 ? 420 : 560;
}
