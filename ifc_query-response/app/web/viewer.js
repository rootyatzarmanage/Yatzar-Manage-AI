function modelViewer(parts,counts){
 const canvas=$('mesh'), gl=canvas.getContext('webgl',{antialias:true,alpha:true,preserveDrawingBuffer:true});
 const colors={Wall:[.79,.84,.86],Beam:[.37,.53,.59],Column:[.31,.49,.53],Door:[.82,.54,.29],Window:[.25,.62,.67],Footing:[.55,.64,.69],StairFlight:[.8,.7,.5],Slab:[.91,.91,.87]};
 const box=canvas.parentNode,options=$('layers'),zoomDefault=1;
 const hasSite=parts.some(p=>p[0]==='GeographicElement')&&parts.some(p=>p[0]!=='GeographicElement');
 if(hasSite){options.options[0].text='Building view';options.add(new Option('All elements','*'))}
 let a=-.58,b=.65,zoom=zoomDefault,list=[],focus=[0,0,0],sizes=[0,0,0],W,H,points=[],triangles=[],lines=[],redraw=false;
 let program,buf,rotation,position,color,normal,translate,extent;
 if(gl){
  function shader(type,code){
   const s=gl.createShader(type);gl.shaderSource(s,code);gl.compileShader(s);
   if(!gl.getShaderParameter(s,gl.COMPILE_STATUS))throw Error(gl.getShaderInfoLog(s));return s
  }
  program=gl.createProgram();
  gl.attachShader(program,shader(gl.VERTEX_SHADER,`
   attribute vec3 point,normal,tint;
   uniform mat3 rotation;
   uniform vec3 origin,scale;
   varying vec3 shade;
   void main(){
    vec3 p=rotation*(point-origin);
    gl_Position=vec4(p*scale,1.);
    vec3 n=normal;
    float light=length(n)<.5?1.:.69+.21*abs(n.z)+.16*dot(n,normalize(vec3(-.6,-.6,1.)));
    shade=tint*light;
   }`));
  gl.attachShader(program,shader(gl.FRAGMENT_SHADER,`
   precision mediump float;
   varying vec3 shade;
   void main(){gl_FragColor=vec4(shade,1.);}`));
  gl.linkProgram(program);gl.useProgram(program);
  rotation=gl.getUniformLocation(program,'rotation');translate=gl.getUniformLocation(program,'origin');extent=gl.getUniformLocation(program,'scale');
  buf=gl.createBuffer();gl.bindBuffer(gl.ARRAY_BUFFER,buf);
  for(const [i,k] of ['point','normal','tint'].entries()){
   const ix=gl.getAttribLocation(program,k);gl.enableVertexAttribArray(ix);gl.vertexAttribPointer(ix,3,gl.FLOAT,false,36,i*12)
  }
  gl.enable(gl.DEPTH_TEST);gl.depthFunc(gl.LEQUAL);gl.clearColor(0,0,0,0)
 }
 const subtract=(u,v)=>u.map((x,i)=>x-v[i]);
 const normalOf=(p,q,r)=>{
  const u=subtract(q,p),v=subtract(r,p);
  const c=[u[1]*v[2]-u[2]*v[1],u[2]*v[0]-u[0]*v[2],u[0]*v[1]-u[1]*v[0]];
  const d=Math.hypot(...c)||1;return c.map(x=>x/d)
 };
 function change(){
  list=parts.filter(p=>options.value==='*'||(options.value?p[0]===options.value:!hasSite||p[0]!=='GeographicElement'));
  zoom=1;points=[];triangles=[];lines=[];
  let low=[Infinity,Infinity,Infinity],high=[-Infinity,-Infinity,-Infinity];
  for(const [kind,id,coords,faces,edges] of list){
   let v=[];
   for(let i=0;i<coords.length;i+=3){
    const xyz=coords.slice(i,i+3);v.push(xyz);
    xyz.forEach((x,j)=>{low[j]=Math.min(low[j],x);high[j]=Math.max(high[j],x)})
   }
   const tint=options.value&&options.value!=='*'?[.13,.72,.62]:colors[kind]||[.64,.73,.79];
   for(let i=0;i<faces.length;i+=3){
    const vs=faces.slice(i,i+3).map(ix=>v[ix]),n=normalOf(...vs);
    triangles.push([vs,n,tint]);for(const vertex of vs)points.push(...vertex,...n,...tint);
   }
   for(const index of edges)lines.push(...v[index],0,0,0,.20,.32,.35)
  }
  focus=low.map((x,i)=>(x+high[i])/2);sizes=subtract(high,low);
  if(gl)gl.bufferData(gl.ARRAY_BUFFER,new Float32Array(points.concat(lines)),gl.STATIC_DRAW);
  const total=counts[options.value]??(Object.values(counts).reduce((a,b)=>a+b,0)-(hasSite&&!options.value?counts.GeographicElement:0));
  $('coverage').textContent=list.length+' of '+total+' elements shown'+(total>list.length?' · partial preview':'');
  request()
 }
 function paint(){
  redraw=false;
  const dpr=Math.min(2,window.devicePixelRatio||1);
  W=canvas.width=Math.round(canvas.clientWidth*dpr);H=canvas.height=Math.round(canvas.clientHeight*dpr);
  if(!W||!H)return;
  let ca=Math.cos(a),sa=Math.sin(a),cb=Math.cos(b),sb=Math.sin(b);
  const R=[ca,sa*sb,sa*cb,-sa,ca*sb,ca*cb,0,cb,-sb];
  let dx=0,dy=0;
  for(let i=0;i<points.length;i+=9){
   const x=points[i]-focus[0],y=points[i+1]-focus[1],z=points[i+2]-focus[2];
   dx=Math.max(dx,Math.abs(R[0]*x+R[3]*y));dy=Math.max(dy,Math.abs(R[1]*x+R[4]*y+R[7]*z));
  }
  const fit=zoom*.87*Math.min(W/(2*dx||1),H/(2*dy||1));
  if(gl){
   gl.viewport(0,0,W,H);gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT);
   gl.uniformMatrix3fv(rotation,false,R);gl.uniform3fv(translate,focus);gl.uniform3f(extent,fit*2/W,fit*2/H,1/Math.max(1,Math.hypot(...sizes)));
   gl.enable(gl.POLYGON_OFFSET_FILL);gl.polygonOffset(1,2);gl.drawArrays(gl.TRIANGLES,0,points.length/9);gl.disable(gl.POLYGON_OFFSET_FILL);
   gl.drawArrays(gl.LINES,points.length/9,lines.length/9)
  }else{
   const ctx=canvas.getContext('2d'),project=v=>{
    const [x,y,z]=subtract(v,focus);
    return [W/2+fit*(R[0]*x+R[3]*y),H/2-fit*(R[1]*x+R[4]*y+R[7]*z),R[2]*x+R[5]*y+R[8]*z]
   };
   const faces=triangles.map(([vs,n,t])=>{const v=vs.map(project);return [v.reduce((s,p)=>s+p[2],0),v,t.map(c=>Math.round(c*255*(.69+.29*Math.abs(n[2]))))]});
   for(const [,vs,c] of faces.sort((u,v)=>v[0]-u[0])){
    ctx.beginPath();vs.forEach(([x,y])=>ctx.lineTo(x,y));ctx.closePath();ctx.fillStyle='rgb('+c.join(',')+')';ctx.fill();ctx.lineWidth=.45;ctx.strokeStyle='rgba(13,53,66,.4)';ctx.stroke()
   }
  }
 }
 function request(){if(!redraw){redraw=true;requestAnimationFrame(paint)}}
 let drag=null;
 canvas.onpointerdown=e=>{canvas.setPointerCapture(e.pointerId);drag=[e.clientX,e.clientY]};
 canvas.onpointerup=canvas.onpointercancel=()=>drag=null;
 canvas.onpointermove=e=>{if(!drag)return;a+=(e.clientX-drag[0])*.009;b=Math.max(-1.45,Math.min(1.57,b+(e.clientY-drag[1])*.009));drag=[e.clientX,e.clientY];request()};
 const magnify=x=>{zoom=Math.min(5,Math.max(.5,zoom*x));request()};
 canvas.onwheel=e=>{e.preventDefault();magnify(e.deltaY<0?1.1:.91)};
 $('plus').onclick=()=>magnify(1.2);$('minus').onclick=()=>magnify(1/1.2);
 $('home').onclick=()=>{a=-.58;b=.65;options.value='';change()};
 $('topview').onclick=()=>{a=0;b=Math.PI/2;zoom=1;request()};
 options.onchange=change;
 new ResizeObserver(request).observe(box);change();
 return type=>{options.value=type;change()}
}
