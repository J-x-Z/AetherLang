// Procedural geometry. Each shape uses the same ceramic shell, ink visor,
// luminous core and light rig. No textures, external models or image frames.
const TAU=2*Math.PI;
const smooth=(a,b,u)=>a+(b-a)*u;
const palette=(a,b,u)=>a.map((v,i)=>smooth(v,b[i],u));
const WHITE=[1,.972,.91],ROSE=[1,.64,.74];
const PAPER=[1,.997,.965];
const tintFor=t=>palette([.18,.88,.96],[.7,.55,.99],t);
function xyz(rx=0,ry=0,rz=0){
  const x=Math.cos(rx),a=Math.sin(rx),y=Math.cos(ry),b=Math.sin(ry),z=Math.cos(rz),c=Math.sin(rz);
  return [y*z,y*c,-b, a*b*z-x*c,a*b*c+x*z,a*y, x*b*z+a*c,x*b*c-a*z,x*y];
}
function transform(m,p){
  return [0,1,2].map(i=>m[i]*p[0]+m[i+3]*p[1]+m[i+6]*p[2]);
}
function geometry(g,kind,uCount,vCount){
  const vertices=[],indices=[];
  for(let j=0;j<=vCount;j++){
    const t=j/vCount, v=(kind==="orb"?t*.5-.25:t)*TAU;
    for(let i=0;i<=uCount;i++){
      const s=i/uCount,u=TAU*s;
      const a=Math.sin(u),b=Math.cos(u),c=Math.sin(v),d=Math.cos(v);
      if(kind==="ring")vertices.push(a,b,0,a*d,b*d,c);
      else vertices.push(a*d,c,b*d,a*d,c,b*d);
      if(i<uCount && j<vCount){
        const l=j*(uCount+1)+i, h=l+uCount+1;
        if(kind==="ring")indices.push(l,h,l+1,h,h+1,l+1);
        else indices.push(l,l+1,h,h,l+1,h+1);
      }
    }
  }
  const vao=g.createVertexArray();g.bindVertexArray(vao);
  const vbo=g.createBuffer(),ebo=g.createBuffer();
  g.bindBuffer(g.ARRAY_BUFFER,vbo);
  g.bufferData(g.ARRAY_BUFFER,new Float32Array(vertices),g.STATIC_DRAW);
  g.bindBuffer(g.ELEMENT_ARRAY_BUFFER,ebo);
  g.bufferData(g.ELEMENT_ARRAY_BUFFER,new Uint16Array(indices),g.STATIC_DRAW);
  for(let k=0;k<2;k++){
    g.enableVertexAttribArray(k);g.vertexAttribPointer(k,3,g.FLOAT,false,24,k*12);
  }
  return {vao,count:indices.length,dispose(){g.deleteVertexArray(vao);g.deleteBuffer(vbo);g.deleteBuffer(ebo);}};
}

const vertex='#version 300 es\n'+[
'precision highp float;',
'layout(location=0) in vec3 p;',
'layout(location=1) in vec3 n;',
'uniform vec2 zoom;',
'uniform vec3 size,center;',
'uniform mat3 rot,view;',
'uniform vec4 shape;',
'uniform float tube;',
'out vec3 point,normal,local;',
'void main(){',
' vec3 v=p*size+n*tube;',
' vec3 d=tube>0.?n:n/size;',
' if(shape.x>0.){',
'   float f=max(p.y,0.); float tip=pow(f,12.);',
'   v.xz*=1.-shape.x*.24*p.y;',
'   v.y+=shape.x*.38*tip;',
'   v.z-=shape.x*.19*tip;',
'   v.x+=shape.x*.055*tip;',
'   d.y+=shape.x*(.23*(1.-p.y*p.y)-.6*tip);',
' }',
' if(shape.y!=0.){',
'   v.y+=shape.y*p.x*p.x;d.x-=2.*shape.y*p.x*d.y/size.x;',
' }',
' vec3 q=view*(rot*v+center);',
' local=p;point=q;normal=normalize(view*rot*d);',
' gl_Position=vec4(q.xy*zoom,-q.z*.15,1.-q.z*.046);',
'}'].join('\n');
const fragment='#version 300 es\n'+[
'precision highp float;',
'in vec3 point,normal,local;',
'uniform vec4 paint,shape;',
'uniform float kind,blink,mood;',
'uniform vec3 lightColor;',
'out vec4 color;',
'float band(float r,float edge){float aa=max(fwidth(r)*.62,.0009);return 1.-smoothstep(edge-aa,edge+aa,r);}',
'float superOval(vec2 p,float k){vec2 q=pow(abs(p),vec2(k));return pow(q.x+q.y,1./k);}',
'float boxLight(vec3 r, vec3 a,vec2 sz){',
' vec3 x=normalize(cross(vec3(0,1,0),a)); vec3 y=cross(a,x);',
' vec2 uv=vec2(dot(r,x),dot(r,y))/sz;',
' return (1.-smoothstep(.65,1.18,superOval(uv,3.5)))*max(0.,dot(a,r));',
'}',
'void main(){',
' vec3 N=normalize(normal);vec3 V=normalize(vec3(0,0,1)-point*.046);',
' float nv=max(dot(N,V),0.);vec3 R=reflect(-V,N);',
' vec3 key=normalize(vec3(-.48,.76,.54));vec3 fill=normalize(vec3(.84,.5,-.42));',
' float diff=dot(N,key)*.5+.5;float fres=pow(1.-nv,3.);',
' float left=boxLight(R,normalize(vec3(-.69,.75,.32)),vec2(.32,.18));',
' float right=boxLight(R,normalize(vec3(.95,.34,-.32)),vec2(.1,.6));',
' float sky=smoothstep(.03,.84,R.y);',
' float broad=pow(max(dot(R,key),0.),12.);',
' float rim=pow(max(dot(N,fill),0.),3.);',
' vec3 refl=vec3(.97,.99,1.)*(.52*left+.42*right+.16*broad);',
' vec3 base=paint.rgb;',
' float shade=.64+.35*diff+.045*N.y;',
' vec3 lit=base*shade+vec3(.022,.046,.085)*(1.-diff)+vec3(.11,.078,.036)*diff*diff;',
' lit+=vec3(.18,.22,.26)*rim+vec3(.25,.56,.64)*fres*.4+refl*.75;',
' lit+=lightColor*.064*max(-N.y,0.);',
' float alpha=paint.a;',
' if(kind==1.){',
'   vec2 uv=local.xy;uv.y-=.115;',
'   float mask=superOval(uv/vec2(.812,.441),2.55);',
'   float bevel=band(mask,1.045)*smoothstep(.91,1.03,mask);',
'   vec3 metal=mix(vec3(.23,.27,.34),vec3(.83,.88,.91),.5+.5*N.y);',
'   lit=mix(lit,lit*.76,band(mask,1.09)*.7);',
'   lit=mix(lit,metal+refl*.85,bevel);',
'   vec3 ink=vec3(.052,.065,.11)+vec3(.12,.16,.225)*sky;',
'   ink+=vec3(.12,.19,.27)*pow(abs(uv.x),3.)+vec3(.05,.09,.13)*max(0.,-N.y);',
'   ink+=.48*refl+.09*sky*vec3(.52,.76,1.);',
'   ink+=lightColor*.15*exp(-29.*abs(.918-mask))*max(0.,-local.y+.25);',
'   vec2 eye=vec2(abs(uv.x)-.306,uv.y-.02);',
'   eye.y+=mood*(eye.x*eye.x*4.4-.026);',
'   float tall=mix(.019,.157-.079*mood,blink);',
'   float groove=superOval(eye/vec2(.061+.028*mood,tall),2.35);',
'   vec3 cyan=mix(vec3(.35,.96,1.),lightColor,.22);',
'   ink+=cyan*.62*exp(-length(eye*vec2(9.,6.))*2.1);',
'   ink=mix(ink,cyan+vec3(.18,.12,.09)*(.7+eye.y),band(groove,1.));',
'   vec2 cheek=vec2(abs(uv.x)-.512,uv.y+.124);',
'   float rosy=length(cheek/vec2(.124,.072));',
'   ink+=vec3(.96,.35,.45)*exp(-rosy*rosy*1.4)*.5;',
'   ink=mix(ink,vec3(1.,.69,.76),band(length(cheek/vec2(.065,.019)),1.)*.95);',
'   float smile=abs(length((uv+vec2(0,.045))*vec2(1.,1.25))-.107);',
'   ink=mix(ink,cyan,band(smile,.012)*(1.-smoothstep(-.093,-.082,uv.y)));',
'   lit=mix(lit,ink,band(mask,1.));',
'   float socket=length((local.xy+vec2(0,.576))*vec2(1.,.94));',
'   lit=mix(lit,.7*lit,band(socket,.213)*.7);',
'   lit=mix(lit,metal+refl,band(socket,.192));',
'   lit=mix(lit,vec3(.076,.11,.16)+refl*.3,band(socket,.158));',
'   lit+=lightColor*exp(-abs(socket-.113)*50.)*.74;',
'   lit=mix(lit,lightColor+.36,band(abs(socket-.113),.019));',
'   lit=mix(lit,lightColor+.18,band(socket,.047));',
'   if(local.z<0.)lit=base*shade+refl*.75+lightColor*.12*fres;',
' } else if(kind==2.){',
'   vec3 glass=mix(vec3(.9,.985,1.),base,.41+.42*abs(N.y));',
'   lit=mix(glass*.78,vec3(.97,.96,1.),sky)+refl+.22*broad;',
'   lit+=base*pow(1.-nv,1.35)*.49+rim*.28;',
'   lit=mix(lit,mix(vec3(.39,.62,.76),base,.7),.63*band(nv,.27));',
'   alpha*=.72+.28*fres;',
' } else if(kind==3.){',
'   lit=base*(.86+.19*diff)+vec3(.25)*sky+refl;',
' } else if(kind==4.){',
'   lit=base*(.47+.31*diff)+refl+vec3(.32,.38,.44)*sky+fres*.25;',
' }',
' color=vec4(lit,alpha);',
'}'].join('\n');

function webgl(g){
  const program=g.createProgram();
  for(const [code,type] of [[vertex,g.VERTEX_SHADER],[fragment,g.FRAGMENT_SHADER]]){
    const stage=g.createShader(type);g.shaderSource(stage,code);g.compileShader(stage);
    if(!g.getShaderParameter(stage,g.COMPILE_STATUS))throw Error(g.getShaderInfoLog(stage));
    g.attachShader(program,stage);g.deleteShader(stage);
  }
  g.linkProgram(program);
  if(!g.getProgramParameter(program,g.LINK_STATUS))throw Error(g.getProgramInfoLog(program));
  const loc={};
  for(const key of "zoom size center rot view paint kind blink mood shape tube lightColor".split(" "))
    loc[key]=g.getUniformLocation(program,key);
  const shell=geometry(g,"orb",96,64),round=geometry(g,"orb",40,30),
        tiny=geometry(g,"orb",20,12),ring=geometry(g,"ring",80,12);
  g.enable(g.DEPTH_TEST);g.enable(g.BLEND);
  g.blendFuncSeparate(g.SRC_ALPHA,g.ONE_MINUS_SRC_ALPHA,g.ONE,g.ONE_MINUS_SRC_ALPHA);
  g.enable(g.CULL_FACE);
  g.clearColor(0,0,0,0);
  return {
    kind:"WebGL 2",
    dispose(){for(const item of [shell,round,tiny,ring])item.dispose();g.deleteProgram(program);},
    render(f,w,h,unit){
      const {t,drop,hare,ray,yaw,pitch,blink,mood,radius,tint,width,spread,lift,light,bob,low}=f;
      const ink=tintFor(tint),lightC=palette(ink,[1,1,1],.3*light),view=xyz(pitch,yaw,.027*Math.sin(t*1.34));
      const y0=bob+lift-.13-.14*hare;
      function part(mesh,center,size,rotation,base,kind=0,tube=0,deform=[0,0],alpha=1){
        if(size[0]<=.003 || size[1]<=.003)return;
        g.uniform3f(loc.center,center[0],center[1]+y0,center[2]);
        g.uniform3fv(loc.size,size);
        g.uniformMatrix3fv(loc.rot,false,xyz(...rotation));
        g.uniform4f(loc.paint,...base,alpha);
        g.uniform4f(loc.shape,...deform,0,0);
        g.uniform1f(loc.kind,kind);g.uniform1f(loc.tube,tube);
        g.bindVertexArray(mesh.vao);g.drawElements(g.TRIANGLES,mesh.count,g.UNSIGNED_SHORT,0);
      }
      const orb=(center,size,angle,base=WHITE,k=0,d=[0,0],a=1)=>part(Math.max(...size)<.11?tiny:round,center,size,angle,base,k,0,d,a);
      const loop=(center,r,thick,angle,base,k=3)=>part(ring,center,[r,r,r],angle,base,k,thick);
      g.useProgram(program);g.viewport(0,0,w,h);g.clear(g.COLOR_BUFFER_BIT|g.DEPTH_BUFFER_BIT);
      g.uniform2f(loc.zoom,unit*2/w,unit*2/h);
      g.uniform3fv(loc.lightColor,lightC);g.uniform1f(loc.blink,blink);g.uniform1f(loc.mood,mood);
      g.uniformMatrix3fv(loc.view,false,view);
      part(shell,[0,0,0],[.84*width+.105*ray,.82-.135*ray,.765],[],WHITE,1,0,[drop,0]);
      const haloHeight=1.38-.29*ray-.33*hare;
      const halo=[.5*hare,haloHeight,-.04+.13*hare];
      const tilt=[1.33+.1*Math.sin(t*.98),0,-.19-.5*hare];
      loop(halo,radius,.037,tilt,lightC);
      loop(halo,radius+.026,.01,tilt,PAPER,0);
      const haloPos=transform(xyz(...tilt),[radius*Math.cos(t),radius*Math.sin(t),0]);
      orb(haloPos.map((c,i)=>c+halo[i]),[.055,.055,.055],[],ink,3);
      for(const sign of [-1,1]){
        const sw=Math.sin(t*2.2+.1)*.055;
        const hand=[sign*(1.01+.15*spread-.23*ray),-.21+sw+.15*mood-.25*ray,.035+.26*ray];
        const angle=[.07,.2*sign,sign*(.42+.7*spread+.16*Math.sin(t*2.3)+.33*mood)];
        const handSize=1-.28*ray;
        orb(hand,[.152*handSize,.222*handSize,.15*handSize],angle,PAPER);
        const thumb=transform(xyz(...angle),[-sign*.115,.053,.056]);
        orb(thumb.map((v,i)=>v+hand[i]),[.07,.089,.071],angle,PAPER);
        if(hare>.002){
          const lean=sign*(-.12-.38*spread-.085*Math.sin(t*2+.34*sign));
          const ear=[sign*(.32+.18*spread),.59+hare*.42,-.03];
          const earR=[.22,0,lean];
          orb(ear,[.20*hare,.674*hare,.165*hare],earR,WHITE);
          orb([ear[0],ear[1]+.045,.045],[.129*hare,.51*hare,.12*hare],earR,palette(ROSE,ink,.3));
          orb([sign*.405,-.66,.3],[.238*hare,.166*hare,.272*hare],[.1,-.2*sign],PAPER);
        }
        if(ray>.002){
          const arc=sign*(.15+.37*spread+.10*Math.sin(2*t));
          const wing=[sign*.98,.09,-.05];
          orb(wing,[.89*ray,.271*ray,.43*ray],[.2,.15*sign,arc],WHITE,0,[0,.15]);
          orb([sign*1.06,.135,.047],[.75*ray,.211*ray,.382*ray],[.2,.15*sign,arc],ink,2,[0,.19]);
          orb([sign*.47,-.46,-.32],[.145*ray,.48*ray,.19*ray],[.22,0,sign*.48],lightC,2);
          orb([sign*.51,.51,.08],[.146*ray,.386*ray,.15*ray],[.04,0,-.71*sign],WHITE);
        }
      }
      if(hare>.01)orb([0,-.37,-.78],[.28*hare,.28*hare,.28*hare],[],PAPER);
      if(ray>.01){
        for(let i=0;i<6;i++){
          const scale=ray*(.068-.007*i);
          orb([.22*Math.sin(t*1.7+i*.37),-.76-i*.107,-.36-.06*i],[scale,scale,scale],[],ink,3);
        }
      }
      // Orbiting bubbles. Their phase is presentation-only.
      const count=low?3:9;
      for(let i=0;i<count;i++){
        const phi=i*2.399+t*(.19+.03*(i%3)),rho=1.32+.1*(i%4)+.13*spread;
        const s=(.033+.014*(i%4))*(1.+.13*Math.cos(phi*2));
        orb([rho*Math.sin(phi),.91*Math.cos(phi*1.7)+.21,-.46+.46*Math.cos(phi)],[s,s,s],[],i%3?ink:ROSE,2);
      }
    }
  };
}

function canvas2d(c) {
  if(!c)throw Error("This browser cannot create a drawing surface.");
  const white=["#fffef9","#f6f4ed","#b5c2cd"],blush=["#fff","#ffa9be","#e095b6"];
  function shape(x,y,a,b,color,angle=0){
    if(a<=.001||b<=.001)return;
    c.save();c.translate(x,y);c.rotate(angle);c.scale(a,b);
    if(typeof color==="string")c.fillStyle=color;
    else {
      const fill=c.createRadialGradient(-.36,-.6,.04,-.25,-.36,1.33);
      fill.addColorStop(0,color[0]);fill.addColorStop(.54,color[1]);fill.addColorStop(.94,color[2]);
      fill.addColorStop(1,"#effaff");c.fillStyle=fill;
    }
    c.beginPath();c.arc(0,0,1,0,TAU);c.fill();c.restore();
  }
  function ring(x,y,r,h,theta,w,col){
    c.beginPath();c.ellipse(x,y,r,h,theta,0,TAU);c.lineWidth=w;c.strokeStyle=col;c.stroke();
  }
  return {kind:"Canvas 2D",dispose(){},render(f,w,h,unit){
    const {t,drop,hare,ray,yaw,pitch,blink,mood,radius,tint,width,spread,lift,bob,low}=f;
    const ice="rgb("+tintFor(tint).map(x=>Math.round(x*255)).join(",")+")";
    const glass=["#fff",ice,"#6988bb"];
    c.clearRect(0,0,w,h);c.save();c.translate(w*.5,h*.5);c.scale(unit,unit);
    c.translate(0,.13+.14*hare-bob-lift);c.rotate(-.025*Math.sin(t*1.34)-yaw*.035);
    const y=-1.38+.29*ray+.33*hare;
    ring(.5*hare,y,radius,.11,.18+.4*hare,.08,ice);
    ring(.5*hare,y,radius,.11,.18+.4*hare,.033,"#e7fcff");
    for(const k of [-1,1]){
      const lean=k*(.12+.38*spread);
      shape(k*(.32+.18*spread),-.59-.42*hare,.2*hare,.674*hare,white,lean);
      shape(k*(.32+.18*spread),-.64-.42*hare,.119*hare,.47*hare,blush,lean);
      shape(k*.98,-.07,.89*ray,.277*ray,white,-k*(.18+.42*spread));
      shape(k*1.08,-.1,.74*ray,.175*ray,glass,-k*(.21+.42*spread));
      shape(k*.51,-.54,.15*ray,.392*ray,white,k*.71);
    }
    if(ray>.01)for(let i=0;i<6;i++)shape(.22*Math.sin(t*1.7+i*.37),.76+i*.107,.059*ray,.06*ray,glass);
    if(drop>.01)shape(-yaw*.15,-.67,.268*drop,.49*drop,white,-.18);
    shape(0,0,.84*width+.105*ray,.82-.135*ray,white);
    for(const k of [-1,1]){
      const a=.51+.7*spread+.16*Math.sin(t*2.3);
      const x=k*(1.01+.15*spread-.23*ray),handY=.21-.055*Math.sin(t*2.2)-.15*mood+.25*ray;
      shape(x,handY,.152,.222,white,-k*a);
      shape(x-k*.1,handY-.04,.07,.085,white,-k*a);
      shape(k*.4,.66,.24*hare,.16*hare,white);
    }
    c.save();c.translate(.45*Math.sin(yaw),.38*pitch);c.scale(1-.26*Math.abs(yaw),1);
    shape(0,-.10,.72,.391,["#fff","#6e829c","#475269"]);
    shape(0,-.1,.7,.368,["#526576","#151b2a","#1b2434"]);
    c.shadowColor="#8ef8ff";c.shadowBlur=unit*.054;
    for(const k of [-1,1]){
      shape(k*.259,-.125,.053+.02*mood,.018+(.11-.047*mood)*blink,"#aafaff");
      shape(k*.437,.003,.057,.016,"#ffa8bd");
    }
    c.beginPath();c.arc(0,-.074,.084,.15*Math.PI,.85*Math.PI);c.lineWidth=.02;c.strokeStyle="#97f5ff";c.stroke();
    c.shadowBlur=0;
    shape(0,.476,.154,.142,["#adbfcb","#2a3744","#667988"]);
    ring(0,.476,.092,.084,0,.032,ice);shape(0,.476,.036,.036,ice);c.restore();
    for(let i=0;i<(low?3:9);i++){
      const phi=i*2.399+t*(.19+.03*(i%3)),rho=1.32+.1*(i%4)+.13*spread,s=.031+(i%4)*.015;
      shape(rho*Math.sin(phi),-.91*Math.cos(phi*1.7)-.21,s,s,glass);
    }
    c.restore();
  }};
}

export function createRenderer(canvas,forceCanvas=false){
  let view,closed=false;
  const init=()=>{
    const gl=!forceCanvas && canvas.getContext("webgl2",{alpha:true,antialias:true,powerPreference:"low-power"});
    try {
      view=gl?webgl(gl):canvas2d(canvas.getContext("2d"));
    }catch(e){
      // A canvas with an acquired GL context cannot switch to 2D.
      if(!gl)throw e;
      console.warn("WebGL renderer failed, using Canvas 2D:",e.message);
      const alt=canvas.cloneNode(false);
      canvas.replaceWith(alt);canvas=alt;
      view=canvas2d(canvas.getContext("2d"));
    }
  };
  init();
  function lost(e){e.preventDefault();view=null;}
  function restored(){if(!closed)init();}
  canvas.addEventListener("webglcontextlost",lost);
  canvas.addEventListener("webglcontextrestored",restored);
  let pixels=0;
  function draw(f){
    if(!view || closed)return;
    const box=canvas.getBoundingClientRect();
    if(!box.width||!box.height)return;
    const ratio=Math.min(devicePixelRatio||1,f.low?1:2,Math.sqrt((f.low?480000:1440000)/(box.width*box.height)));
    const w=Math.max(1,Math.round(box.width*ratio)),h=Math.max(1,Math.round(box.height*ratio));
    if(canvas.width!==w || canvas.height!==h){canvas.width=w;canvas.height=h;}
    pixels=w*h;
    view.render(f,w,h,Math.min(w/(3.45+.62*f.ray),h/3.53));
  }
  return {draw,get kind(){return view?.kind||"恢复中";},get pixels(){return pixels;},
    dispose(){
      if(closed)return;closed=true;
      canvas.removeEventListener("webglcontextlost",lost);
      canvas.removeEventListener("webglcontextrestored",restored);
      view?.dispose();canvas.width=canvas.height=1;
    }};
}
