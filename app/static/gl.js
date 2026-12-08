// The renderer: one fragment-shader pass draws the wheel (the centre and the
// sectors) or the whole frame, and the background. The picture maths is the same as optiscan/picture/chain.py.

const VERT = `#version 300 es
in vec2 a;
void main() { gl_Position = vec4(a, 0.0, 1.0); }`;

const FRAG = `#version 300 es
precision highp float;
uniform sampler2D u_tex;
uniform vec2 u_res, u_c, u_origin, u_size, u_dx, u_dy;
uniform float u_r0, u_R, u_gap, u_lod, u_px;
uniform int u_n, u_rot, u_ring, u_hover, u_fill;
uniform vec3 u_cmy[9];
uniform float u_br[9], u_con[9];
uniform float u_sat, u_exposure, u_black, u_white, u_pivot, u_range, u_purity;
out vec4 o;
const vec3 LUMA = vec3(0.2126, 0.7152, 0.0722);
const float PI = 3.14159265358979;

vec2 src(vec2 uv) {
  if (u_rot == 90) return vec2(uv.y, 1.0 - uv.x);
  if (u_rot == 180) return vec2(1.0 - uv.x, 1.0 - uv.y);
  if (u_rot == 270) return vec2(1.0 - uv.y, uv.x);
  return uv;
}
vec3 pipeline(vec3 d, vec3 cmy, float br, float con) {
  d = clamp(d + 3.0 * u_purity * (d - vec3((d.r + d.g + d.b) / 3.0)), 0.0, 1.0);
  float fl = pow(10.0, -u_range);
  vec3 x = (pow(vec3(10.0), u_range * (d - 1.0)) - fl) / (1.0 - fl);
  vec3 g = pow(vec3(10.0), cmy / 100.0);
  x *= g / dot(g, LUMA);
  float e = u_exposure * pow(10.0, br / 100.0);
  x *= e;
  x = x * (1.0 + x / (e * e)) / (1.0 + x);
  x = clamp(x, 0.0, 1.0);
  x = clamp((x - u_black) / (u_white - u_black), 0.0, 1.0);
  float grey = dot(x, LUMA);
  x = clamp(grey + u_sat * (x - grey), 0.0, 1.0);
  vec3 v = mix(1.055 * pow(max(x, vec3(1e-9)), vec3(1.0 / 2.4)) - 0.055, x * 12.92, lessThanEqual(x, vec3(0.0031308)));
  vec3 below = u_pivot * pow(clamp(v, 0.0, u_pivot) / u_pivot, vec3(con));
  vec3 above = 1.0 - (1.0 - u_pivot) * pow((1.0 - clamp(v, u_pivot, 1.0)) / (1.0 - u_pivot), vec3(con));
  return mix(above, below, lessThan(v, vec3(u_pivot)));
}
// uv: a place in the displayed frame; outside it, the grey of the table
vec3 shade(vec2 uv, int which) {
  if (any(lessThan(uv, vec2(0.0))) || any(greaterThan(uv, vec2(1.0)))) return vec3(0.2);
  vec2 s = src(uv);
  vec3 d = u_lod >= 0.0 ? textureLod(u_tex, s, u_lod).rgb : textureGrad(u_tex, s, u_dx, u_dy).rgb;
  return pipeline(d, u_cmy[which], u_br[which], u_con[which]);
}
void main() {
  vec2 p = vec2(gl_FragCoord.x, u_res.y - gl_FragCoord.y);
  vec3 col = vec3(0.251);
  // the frame as it lies under the canvas: whole, or enlarged so that the patch is under the wheel
  vec2 t = (p - u_origin) / u_size;
  if (u_ring == 0) {
    if (all(greaterThanEqual(t, vec2(0.0))) && all(lessThanEqual(t, vec2(1.0)))) col = shade(t, 8);
    o = vec4(col, 1.0);
    return;
  }
  vec2 q = p - u_c;
  float rho = length(q);
  // the body of the wheel: a dark disc that the centre and the sectors are set into
  col = mix(col, vec3(0.135), clamp(u_R + 6.0 * u_px - rho + 0.5, 0.0, 1.0));
  // the centre: the patch as it is now
  float core = clamp(u_r0 - u_gap - rho + 0.5, 0.0, 1.0);
  if (core > 0.0) col = mix(col, shade(t, 8), core);
  float sec = 2.0 * PI / float(u_n);
  float a = atan(-q.y, q.x);
  if (a < 0.0) a += 2.0 * PI;
  int k = int(floor(a / sec + 0.5));
  if (k >= u_n) k = 0;
  float da = a - float(k) * sec;
  if (da > PI) da -= 2.0 * PI;
  // how far inside its sector the point is, in pixels: to the sides, the hole and the rim
  float edge = min(rho * sin(sec * 0.5 - abs(da)) - u_gap * 0.5, min(rho - u_r0, u_R - rho));
  float cover = clamp(edge + 0.5, 0.0, 1.0);
  if (cover > 0.0) {
    // u_fill 1: one picture lies across the whole wheel, each sector its own version of it;
    // u_fill 0: every sector shows what the centre shows, moved to the middle of the sector
    vec2 ts = t;
    if (u_fill == 0) ts -= 0.5 * (u_r0 + u_R) * vec2(cos(float(k) * sec), -sin(float(k) * sec)) / u_size;
    vec3 c = shade(ts, k);
    if (k == u_hover && edge < 2.5 * u_px) c = vec3(0.929, 0.420, 0.129);
    col = mix(col, c, cover);
  }
  o = vec4(col, 1.0);
}`;

export function createRenderer(canvas) {
  const gl = canvas.getContext("webgl2", { antialias: false, preserveDrawingBuffer: true });
  if (!gl) throw new Error("WebGL2 is not available");
  const compile = (type, text) => {
    const sh = gl.createShader(type);
    gl.shaderSource(sh, text);
    gl.compileShader(sh);
    if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(sh));
    return sh;
  };
  const prog = gl.createProgram();
  gl.attachShader(prog, compile(gl.VERTEX_SHADER, VERT));
  gl.attachShader(prog, compile(gl.FRAGMENT_SHADER, FRAG));
  gl.linkProgram(prog);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog));
  gl.useProgram(prog);
  const buf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
  const loc = gl.getAttribLocation(prog, "a");
  gl.enableVertexAttribArray(loc);
  gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
  const u = {};
  for (let i = 0; i < gl.getProgramParameter(prog, gl.ACTIVE_UNIFORMS); i++) {
    const name = gl.getActiveUniform(prog, i).name.replace("[0]", "");
    u[name] = gl.getUniformLocation(prog, name + (gl.getActiveUniform(prog, i).size > 1 ? "[0]" : ""));
  }

  // levels: [{w, h, data: Float32Array RGB}], from the full size down
  function makeTexture(levels) {
    const tex = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
    levels.forEach((l, i) => gl.texImage2D(gl.TEXTURE_2D, i, gl.RGB16F, l.w, l.h, 0, gl.RGB, gl.FLOAT, l.data));
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_BASE_LEVEL, 0);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAX_LEVEL, levels.length - 1);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    return tex;
  }

  // v: everything in device pixels
  function draw(v) {
    gl.viewport(0, 0, canvas.width, canvas.height);
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, v.tex);
    gl.uniform1i(u.u_tex, 0);
    gl.uniform2f(u.u_res, canvas.width, canvas.height);
    gl.uniform2f(u.u_c, ...v.c);
    gl.uniform2f(u.u_origin, v.frame.x, v.frame.y);
    gl.uniform2f(u.u_size, v.frame.w, v.frame.h);
    gl.uniform2f(u.u_dx, ...v.dx);
    gl.uniform2f(u.u_dy, ...v.dy);
    gl.uniform1f(u.u_r0, v.r0);
    gl.uniform1f(u.u_R, v.R);
    gl.uniform1f(u.u_gap, v.gap);
    gl.uniform1f(u.u_lod, v.lod);
    gl.uniform1f(u.u_px, v.px);
    gl.uniform1i(u.u_fill, v.fill);
    gl.uniform1i(u.u_n, v.n);
    gl.uniform1i(u.u_rot, v.rot);
    gl.uniform1i(u.u_ring, v.ring ? 1 : 0);
    gl.uniform1i(u.u_hover, v.hover);
    gl.uniform3fv(u.u_cmy, v.cmy);
    gl.uniform1fv(u.u_br, v.br);
    gl.uniform1fv(u.u_con, v.con);
    gl.uniform1f(u.u_sat, v.sat);
    gl.uniform1f(u.u_exposure, v.exposure);
    gl.uniform1f(u.u_black, v.black);
    gl.uniform1f(u.u_white, v.white);
    gl.uniform1f(u.u_pivot, v.pivot);
    gl.uniform1f(u.u_range, v.range);
    gl.uniform1f(u.u_purity, v.purity);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }

  const free = (tex) => gl.deleteTexture(tex);
  const read = (x, y) => {
    const px = new Uint8Array(4);
    gl.readPixels(x, canvas.height - 1 - y, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, px);
    return Array.from(px.slice(0, 3));
  };
  return { gl, makeTexture, draw, free, read };
}
