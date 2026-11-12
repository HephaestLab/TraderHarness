import { TileType, type OfficeLayout, type PlacedFurniture } from "../types";

/**
 * Footprint (in tiles) that each furniture type blocks for pathfinding.
 * Every furniture type used in the default layout (and by the editor's
 * FURNITURE catalog in webui/src/components/OfficeFloor.tsx) has an entry
 * here — chairs intentionally use [0, 0] since a character must be able to
 * walk onto the chair tile to sit down.
 */
export const FOOTPRINTS: Record<string, [number, number]> = {
  "Desk-2": [2, 2],
  "Chair-2": [0, 0],
  "Small-Plant": [1, 1],
  "Big-Round-Table": [2, 2],
  "Boss-Desk": [2, 2],
  "Boss-Chair": [0, 0],
  "Big-Office-Printer": [1, 2],
  "Water-Dispenser": [1, 2],
  "Filing-Cabinet-Small": [1, 1],
  "Bin": [1, 1],
  "Wall-Graph": [2, 1],
  "Board": [2, 1],
  "Coffee-Machine": [1, 1],
  "Big-Filing-Cabinet": [1, 2],
  "Filing-Cabinet-Tall": [1, 2],
  "Bookshelf": [2, 2],
  "Small-Sofa": [2, 2],
  "Small-Table": [1, 1],
};

/** Four research desks with separate strategy, execution and lounge rooms. */
export function createDefaultOfficeLayout(): OfficeLayout {
  const cols = 30, rows = 16;
  const furniture: PlacedFurniture[] = [
    {uid:'d1',type:'Desk-2',col:3,row:4}, {uid:'c1',type:'Chair-2',col:4,row:6},
    {uid:'d2',type:'Desk-2',col:8,row:4}, {uid:'c2',type:'Chair-2',col:9,row:6},
    {uid:'d3',type:'Desk-2',col:13,row:4}, {uid:'c3',type:'Chair-2',col:14,row:6},
    {uid:'d4',type:'Desk-2',col:18,row:4}, {uid:'c4',type:'Chair-2',col:19,row:6},
    {uid:'p1',type:'Small-Plant',col:1,row:3}, {uid:'p2',type:'Small-Plant',col:22,row:3},
    {uid:'graph',type:'Wall-Graph',col:25,row:3}, {uid:'board',type:'Board',col:23,row:5},
    {uid:'books',type:'Bookshelf',col:2,row:10},
    {uid:'rt',type:'Big-Round-Table',col:5,row:10},
    {uid:'mc1',type:'Chair-2',col:5,row:12}, {uid:'mc2',type:'Chair-2',col:7,row:11},
    {uid:'sofa',type:'Small-Sofa',col:10,row:10}, {uid:'table',type:'Small-Table',col:11,row:13},
    {uid:'coffee',type:'Coffee-Machine',col:13,row:10}, {uid:'p3',type:'Small-Plant',col:13,row:13},
    {uid:'bd',type:'Boss-Desk',col:18,row:10}, {uid:'bc',type:'Boss-Chair',col:19,row:12},
    {uid:'cabinet',type:'Big-Filing-Cabinet',col:22,row:10},
    {uid:'servertall',type:'Filing-Cabinet-Tall',col:26,row:9},
    {uid:'pr',type:'Big-Office-Printer',col:26,row:12},
    {uid:'wd',type:'Water-Dispenser',col:24,row:9},
    {uid:'fc',type:'Filing-Cabinet-Small',col:24,row:12},
    {uid:'bn',type:'Bin',col:28,row:13}, {uid:'p4',type:'Small-Plant',col:28,row:3},
  ];
  const tiles = Array.from({length:cols*rows},(_,i)=>{
    const c=i%cols,r=Math.floor(i/cols);
    return c===0||r===0||c===cols-1||r===rows-1 ? TileType.WALL : TileType.FLOOR;
  }) as number[];
  for(const item of furniture){
    const [w,h]=FOOTPRINTS[item.type]??[0,0];
    for(let r=item.row;r<item.row+h;r++)for(let c=item.col;c<item.col+w;c++)tiles[r*cols+c]=TileType.BLOCKED;
  }
  return {version:1,cols,rows,tiles,furniture};
}
