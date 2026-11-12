import { TILE_SIZE, TileType, type Character, type PlacedFurniture } from '../types';
import type { RunContext } from './officeState';

// Original, code-drawn pixel assets. One material palette and one pixel grid
// keep furniture, architecture and characters consistent at every scale.
const P = {ink:'#172d39',edge:'#314752',wood:'#c89969',woodLight:'#e0bb8d',woodDark:'#976c49',mint:'#65c5aa',mintLight:'#a7e0c7',cream:'#f1e8d3',floor:'#c9c9b9',floorLine:'#b8bbaa',wall:'#405c68',glass:'#213e52',sky:'#527387',steel:'#809ba0',purple:'#a499ce',orange:'#e1a078'};
function rect(g:CanvasRenderingContext2D,x:number,y:number,w:number,h:number,color:string){g.fillStyle=color;g.fillRect(Math.round(x),Math.round(y),w,h);}
function panel(g:CanvasRenderingContext2D,x:number,y:number,w:number,h:number,color:string){rect(g,x+2,y+3,w,h,'#162d3933');rect(g,x,y,w,h,P.ink);rect(g,x+1,y+1,w-2,h-3,color);rect(g,x+2,y+1,w-4,1,'#ffffff35');}
function monitor(g:CanvasRenderingContext2D,x:number,y:number,w=12,h=10,accent=P.mint){rect(g,x+w/2-1,y+h,2,3,P.steel);rect(g,x+w/2-4,y+h+3,8,1,P.ink);panel(g,x,y,w,h,P.glass);rect(g,x+2,y+2,w-4,1,accent);for(let i=0;i<3;i++)rect(g,x+3+i*3,y+h-3-(i%2)*2,2,2+(i%2)*2,accent);}
function plant(g:CanvasRenderingContext2D,x:number,y:number){rect(g,x+4,y+10,8,6,P.woodDark);rect(g,x+3,y+10,10,2,P.cream);rect(g,x+5,y+12,6,4,P.wood);rect(g,x+7,y+2,2,10,'#366957');rect(g,x+1,y+4,6,4,'#548b65');rect(g,x+3,y+1,6,4,'#81af76');rect(g,x+8,y+2,6,5,'#4e8969');rect(g,x+8,y+7,7,3,'#a0c386');}
function chair(g:CanvasRenderingContext2D,x:number,y:number,boss=false){rect(g,x+7,y+10,2,4,P.ink);rect(g,x+3,y+14,10,1,P.ink);panel(g,x+3,y+4,11,7,boss?P.purple:P.mint);panel(g,x+3,y,11,6,boss?'#8176ae':'#4d9d91');rect(g,x+1,y+5,2,6,P.ink);rect(g,x+14,y+5,2,6,P.ink);}
function desk(g:CanvasRenderingContext2D,x:number,y:number,boss=false){rect(g,x+2,y+24,3,8,P.ink);rect(g,x+27,y+24,3,8,P.ink);panel(g,x,y+10,32,17,P.wood);rect(g,x+2,y+12,28,2,P.woodLight);rect(g,x+2,y+23,28,2,P.woodDark);monitor(g,x+3,y,12,11,boss?P.purple:P.mint);monitor(g,x+17,y+1,12,10,boss?P.purple:P.mint);panel(g,x+8,y+17,15,5,P.steel);rect(g,x+10,y+18,11,1,P.cream);rect(g,x+25,y+16,3,4,P.cream);rect(g,x+29,y+17,1,2,P.woodLight);}

export function drawStudioFurniture(g:CanvasRenderingContext2D,item:PlacedFurniture){
  const x=item.col*TILE_SIZE,y=item.row*TILE_SIZE;
  switch(item.type){
    case 'Desk-2':desk(g,x,y);break;
    case 'Boss-Desk':desk(g,x,y,true);break;
    case 'Chair-2':case 'Chair':chair(g,x,y);break;
    case 'Boss-Chair':chair(g,x,y,true);break;
    case 'Small-Plant':plant(g,x,y);break;
    case 'Big-Round-Table':rect(g,x+8,y+24,3,8,P.ink);rect(g,x+23,y+24,3,8,P.ink);rect(g,x+3,y+6,27,23,P.ink);rect(g,x,y+10,32,15,P.ink);rect(g,x+4,y+7,24,20,P.woodLight);rect(g,x+1,y+11,30,12,P.wood);panel(g,x+10,y+10,12,8,P.glass);rect(g,x+4,y+15,4,5,P.cream);rect(g,x+25,y+16,3,3,P.mint);break;
    case 'Board':case 'Wall-Graph':panel(g,x,y,32,16,P.cream);rect(g,x+2,y+2,28,2,P.wall);for(let i=0;i<5;i++){rect(g,x+4+i*5,y+12-i%3*2,3,2+i%3*2,i%2?P.purple:P.mint);}break;
    case 'Small-Sofa':panel(g,x,y+4,32,22,P.mint);panel(g,x+4,y,24,12,'#417e77');rect(g,x+4,y+16,24,1,'#37675e');rect(g,x+15,y+10,1,14,'#37675e');rect(g,x+5,y+4,7,6,P.cream);rect(g,x+20,y+4,6,6,P.orange);rect(g,x+3,y+27,3,4,P.ink);rect(g,x+26,y+27,3,4,P.ink);break;
    case 'Small-Table':panel(g,x,y+2,16,10,P.woodLight);rect(g,x+2,y+12,2,4,P.ink);rect(g,x+12,y+12,2,4,P.ink);rect(g,x+6,y+4,4,4,P.cream);break;
    case 'Bookshelf':panel(g,x,y,32,32,P.woodDark);for(let row=0;row<3;row++){rect(g,x+2,y+2+row*10,28,8,P.ink);for(let i=0;i<7;i++)rect(g,x+3+i*4,y+3+row*10,3,7,[P.cream,P.mint,P.purple,P.orange][(i+row)%4]);rect(g,x+2,y+10+row*10,28,1,P.woodLight);}break;
    case 'Coffee-Machine':panel(g,x,y+8,16,8,P.wood);panel(g,x+2,y,12,10,P.ink);rect(g,x+4,y+2,7,2,P.steel);rect(g,x+8,y+5,4,4,P.cream);rect(g,x+5,y+5,2,1,P.orange);break;
    case 'Water-Dispenser':panel(g,x+4,y,8,10,'#95c2cf');panel(g,x+2,y+10,12,21,P.cream);rect(g,x+4,y+15,8,8,P.ink);rect(g,x+6,y+17,4,5,P.sky);rect(g,x+4,y+12,2,1,P.orange);break;
    case 'Bin':panel(g,x+3,y+3,10,12,P.steel);rect(g,x+2,y+2,12,2,P.ink);break;
    case 'Big-Office-Printer':panel(g,x+1,y+6,14,26,P.steel);rect(g,x+3,y,10,10,P.cream);rect(g,x+3,y+13,10,5,P.ink);rect(g,x+5,y+14,8,6,P.cream);rect(g,x+3,y+26,10,2,P.wall);break;
    default:{const tall=item.type==='Filing-Cabinet-Tall'||item.type==='Big-Filing-Cabinet';panel(g,x,y,16,tall?32:16,P.wall);for(let row=0;row<(tall?4:2);row++){rect(g,x+2,y+2+row*7,12,5,P.steel);rect(g,x+7,y+3+row*7,3,1,P.ink);rect(g,x+3,y+3+row*7,1,1,P.mint);}break;}
  }
}

function drawPerson(g:CanvasRenderingContext2D,ch:Character){
  const x=Math.round(ch.x)-7,y=Math.round(ch.y)-15;
  const skin=['#e5b990','#c99172','#edc8a6','#ae785e'][ch.palette%4];
  const hair=['#38414a','#6e4b38','#8a6241','#263541'][ch.palette%4];
  const shirt=[P.mint,P.purple,P.orange,'#7faed0'][ch.palette%4];
  const step=ch.state==='walk'?(ch.frame%2)*2:0;
  rect(g,x+2,y+22,12,2,'#172d3938');
  rect(g,x+4,y+17,3,6-step,P.ink);rect(g,x+9,y+17,3,4+step,P.ink);
  rect(g,x+3,y+9,10,9,P.ink);rect(g,x+4,y+10,8,8,shirt);rect(g,x+7,y+11,2,5,P.cream);
  rect(g,x+1,y+11,3,7-step,skin);rect(g,x+12,y+11,3,7,skin);
  rect(g,x+3,y,10,10,hair);rect(g,x+4,y+3,8,7,skin);rect(g,x+3,y,10,4,hair);rect(g,x+2,y+2,2,4,hair);
  if(ch.dir!==3){rect(g,x+(ch.dir===1?4:6),y+5,1,1,P.ink);rect(g,x+(ch.dir===2?11:10),y+5,1,1,P.ink);rect(g,x+7,y+8,3,1,'#af795e');}else rect(g,x+4,y+3,8,4,hair);
  if(ch.bubble){panel(g,x+11,y-10,16,9,P.cream);rect(g,x+12,y-1,2,2,P.cream);const color=ch.bubble.icon==='buy'?P.mint:ch.bubble.icon==='sell'?P.orange:P.purple;for(let i=0;i<3;i++)rect(g,x+15+i*3,y-6,2,2,color);}
}

export function renderStudioFrame(ctx:CanvasRenderingContext2D,canvasWidth:number,canvasHeight:number,tiles:number[],cols:number,rows:number,furniture:PlacedFurniture[],characters:Character[],zoom:number,panX:number,panY:number,_images:Map<string,HTMLImageElement>,_sheet:HTMLImageElement|null,showGrid:boolean,runContext:RunContext|null=null,_sparklines=true){
  const w=cols*TILE_SIZE,h=rows*TILE_SIZE;
  const offsetX=Math.floor((canvasWidth-w*zoom)/2)+Math.round(panX),offsetY=Math.floor((canvasHeight-h*zoom)/2)+Math.round(panY);
  ctx.clearRect(0,0,canvasWidth,canvasHeight);rect(ctx,0,0,canvasWidth,canvasHeight,'#101b24');ctx.imageSmoothingEnabled=false;
  ctx.save();ctx.translate(offsetX,offsetY);ctx.scale(zoom,zoom);
  rect(ctx,0,6,w,h,'#08151c');rect(ctx,0,0,w,h-4,P.ink);rect(ctx,4,4,w-8,h-12,P.floor);
  for(let y=32;y<h-12;y+=16){rect(ctx,8,y,w-16,1,P.floorLine);for(let x=8+(y%32?16:0);x<w-8;x+=32)rect(ctx,x,y,1,Math.min(16,h-12-y),P.floorLine);}
  // Navy north wall and tall windows overlooking an abstract skyline.
  rect(ctx,4,4,w-8,30,P.wall);rect(ctx,4,31,w-8,3,P.woodDark);
  for(let x=32;x<w-60;x+=88){panel(ctx,x,8,70,20,P.glass);rect(ctx,x+2,10,66,8,P.sky);for(let i=0;i<11;i++){const bh=3+(i*7+x)%9;rect(ctx,x+3+i*6,27-bh,5,bh,'#304c62');rect(ctx,x+4+i*6,28-bh,1,2,'#d8cdaa');}rect(ctx,x+34,8,2,20,P.steel);rect(ctx,x,28,70,2,P.woodLight);}
  // Quiet work carpets and a clear continuous circulation spine.
  panel(ctx,30,51,318,64,'#91aaa2');rect(ctx,33,54,312,58,'#a3b6aa');
  panel(ctx,33,145,100,82,'#b5a7bc');rect(ctx,36,148,94,76,'#c5b9c8');
  panel(ctx,272,145,109,82,'#9ba9be');rect(ctx,275,148,103,76,'#b2becd');
  rect(ctx,153,147,78,82,'#b8b9a8');
  for(let x=25;x<w-24;x+=16){rect(ctx,x,128,6,1,'#8c9c92');}
  // Glass dividers frame rooms without obstructing their entrances.
  rect(ctx,251,148,2,77,'#4e7f7c');rect(ctx,253,148,3,77,'#94b5ae');rect(ctx,251,148,38,2,'#4e7f7c');
  const things=[...furniture.map(item=>({z:item.row*16+(item.type.includes('Chair')?6:26),draw:()=>drawStudioFurniture(ctx,item)})),...characters.map(ch=>({z:ch.y+8,draw:()=>drawPerson(ctx,ch)}))];
  things.sort((a,b)=>a.z-b.z).forEach(item=>item.draw());
  // Clear, compact labels remain outside furniture silhouettes.
  ctx.textAlign='left';ctx.textBaseline='top';ctx.font='bold 6px monospace';ctx.fillStyle=P.wall;
  ctx.fillText('01 / RESEARCH',33,41);ctx.fillText('02 / STRATEGY',36,136);ctx.fillText('03 / EXECUTION',275,136);ctx.fillText('LOUNGE',160,136);
  ctx.fillStyle=P.cream;ctx.font='bold 5px monospace';ctx.fillText('TH',w-32,15);rect(ctx,w-33,24,15,2,P.mint);
  for(const ch of characters){const cx=ch.x,cy=ch.y+12;const short=ch.name.length>15?ch.name.slice(0,13)+'…':ch.name;ctx.font='5px sans-serif';const tw=Math.min(84,ctx.measureText(short).width+8);const bx=Math.max(6,Math.min(w-tw-6,cx-tw/2));panel(ctx,bx,cy,tw,9,P.ink);ctx.fillStyle=runContext?.agents.find(a=>a.id===ch.id)?.color??P.mintLight;ctx.textAlign='center';ctx.fillText(short,bx+tw/2,cy+2);ctx.textAlign='left';}
  if(showGrid){ctx.strokeStyle='#172d3940';ctx.lineWidth=.5;for(let c=0;c<cols;c++)for(let r=0;r<rows;r++){if(tiles[r*cols+c]!==TileType.VOID)ctx.strokeRect(c*16,r*16,16,16);}}
  ctx.restore();return{offsetX,offsetY};
}
