const DAYS = ['SUN', 'MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT'];
const MONTHS = ['JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC'];

export class Timeline {
  constructor(canvas, { onScrub, onSelectEvent, onLive } = {}) {
    this.canvas = canvas;
    this.wrap = canvas.parentElement;
    this.ctx = canvas.getContext('2d');
    this.onScrub = onScrub || (() => {});
    this.onSelectEvent = onSelectEvent || (() => {});
    this.onLive = onLive || (() => {});
    this.t0 = null;
    this.windowS = 7 * 86400;
    this.timeline = null;
    this.fleetEvents = [];
    this.selectedId = null;
    this.selectedTca = null;
    this.currentT = 0;
    this.hoverEvent = null;
    this.hoverX = 0;
    this.hoverY = 0;
    this.dragging = false;
    this.dragMoved = false;
    this.markerCandidate = null;
    this.dirty = true;
    this._lastW = 0;
    this._lastH = 0;
    this._bind();
    this._resize();
    const loop = () => {
      requestAnimationFrame(loop);
      this._resize();
      if (this.dirty) {
        this.dirty = false;
        this._draw();
      }
    };
    loop();
  }

  setData({ t0Iso, windowS, timeline, fleetEvents, selectedId }) {
    this.t0 = t0Iso ? new Date(t0Iso) : null;
    this.windowS = windowS || 7 * 86400;
    this.timeline = timeline || null;
    this.fleetEvents = fleetEvents || [];
    this.selectedId = selectedId || null;
    this.dirty = true;
  }

  setTime(t_s) {
    this.currentT = Math.max(0, Math.min(this.windowS, t_s));
    this.dirty = true;
  }

  setSelected(eventId, tcaS) {
    this.selectedId = eventId;
    this.selectedTca = tcaS;
    this.dirty = true;
  }

  setLive(isLive) {
    this.live = isLive;
    this.dirty = true;
  }

  _resize() {
    const w = this.wrap.clientWidth || 800;
    const h = this.wrap.clientHeight || 80;
    if (w === this._lastW && h === this._lastH) return;
    this._lastW = w;
    this._lastH = h;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    this.canvas.width = Math.round(w * dpr);
    this.canvas.height = Math.round(h * dpr);
    this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    this.dirty = true;
  }

  _geom() {
    const w = this._lastW || 800;
    const h = this._lastH || 80;
    return { left: 8, right: w - 8, top: 8, bottom: h - 18, w, h, plotW: w - 16, plotH: h - 26 };
  }

  _xFor(t_s) {
    const g = this._geom();
    return g.left + Math.max(0, Math.min(1, t_s / this.windowS)) * g.plotW;
  }

  _tFor(x) {
    const g = this._geom();
    return Math.max(0, Math.min(this.windowS, ((x - g.left) / g.plotW) * this.windowS));
  }

  _markerPositions() {
    const g = this._geom();
    const baseY = g.bottom - 9;
    return this.fleetEvents.map((ev) => ({
      ev,
      x: this._xFor(ev.tca_s),
      y: baseY,
    }));
  }

  _draw() {
    const ctx = this.ctx;
    const g = this._geom();
    const { w, h, left, right, top, bottom, plotW } = g;
    ctx.clearRect(0, 0, w, h);

    // Background panel glow
    const bg = ctx.createLinearGradient(0, top, 0, bottom);
    bg.addColorStop(0, 'rgba(8, 22, 42, 0.35)');
    bg.addColorStop(1, 'rgba(3, 9, 19, 0.12)');
    ctx.fillStyle = bg;
    ctx.fillRect(left, top, plotW, bottom - top);

    // Day grid + labels
    const nDays = Math.max(1, Math.round(this.windowS / 86400));
    ctx.font = '500 8px "JetBrains Mono", monospace';
    ctx.textBaseline = 'top';
    for (let d = 0; d <= nDays; d++) {
      const x = left + (d / nDays) * plotW;
      ctx.strokeStyle = d === 0 || d === nDays ? 'rgba(112,196,255,0.22)' : 'rgba(112,196,255,0.1)';
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(x + 0.5, top);
      ctx.lineTo(x + 0.5, bottom);
      ctx.stroke();
      if (d < nDays) {
        let label = `D+${d}`;
        if (this.t0) {
          const date = new Date(this.t0.getTime() + d * 86400000);
          label = `${DAYS[date.getUTCDay()]} ${String(date.getUTCDate()).padStart(2, '0')} ${MONTHS[date.getUTCMonth()]}`;
        }
        ctx.fillStyle = d === 0 ? 'rgba(157, 214, 255, 0.9)' : 'rgba(120, 148, 180, 0.85)';
        ctx.fillText(label, x + 5, bottom + 4);
      }
    }
    // Half-day minor ticks
    ctx.strokeStyle = 'rgba(112,196,255,0.06)';
    for (let d = 0; d < nDays; d++) {
      for (const frac of [0.25, 0.5, 0.75]) {
        const x = left + ((d + frac) / nDays) * plotW;
        ctx.beginPath();
        ctx.moveTo(x + 0.5, bottom - 4);
        ctx.lineTo(x + 0.5, bottom);
        ctx.stroke();
      }
    }

    // Histogram
    const tl = this.timeline;
    const histTop = top + 4;
    const histBase = bottom - 22;
    const histH = Math.max(8, histBase - histTop);
    if (tl && tl.catalog && tl.catalog.length) {
      const nBins = tl.catalog.length;
      const maxCount = Math.max(1, ...tl.catalog, ...(tl.fleet || []));
      const barW = plotW / nBins;
      for (let i = 0; i < nBins; i++) {
        const c = tl.catalog[i] || 0;
        const f = tl.fleet ? tl.fleet[i] || 0 : 0;
        const total = c + f;
        if (total <= 0) continue;
        const bh = Math.max(1.5, (total / maxCount) * histH);
        const x = left + i * barW;
        const alpha = 0.18 + 0.45 * Math.sqrt(total / maxCount);
        ctx.fillStyle = `rgba(77, 227, 255, ${alpha.toFixed(3)})`;
        ctx.fillRect(x + 0.7, histBase - bh, Math.max(1, barW - 1.4), bh);
        if (f > 0) {
          const fh = Math.max(1.5, (f / maxCount) * histH);
          ctx.fillStyle = 'rgba(65, 255, 176, 0.85)';
          ctx.fillRect(x + 0.7, histBase - fh, Math.max(1, barW - 1.4), fh);
        }
      }
      // Baseline
      ctx.strokeStyle = 'rgba(112,196,255,0.18)';
      ctx.beginPath();
      ctx.moveTo(left, histBase + 0.5);
      ctx.lineTo(right, histBase + 0.5);
      ctx.stroke();
    }

    // Fleet event markers and burn markers
    const markers = this._markerPositions();
    for (const { ev, x, y } of markers) {
      const selected = ev.id === this.selectedId;
      const requires = ev.requires_maneuver;
      const color = selected ? '#ffb547' : requires ? '#ff5c7a' : '#41ffb0';
      const r = selected ? 5.5 : requires ? 4 : 3;
      ctx.save();
      ctx.translate(x, y);
      ctx.rotate(Math.PI / 4);
      ctx.fillStyle = color;
      ctx.shadowColor = color;
      ctx.shadowBlur = selected ? 14 : 6;
      ctx.fillRect(-r / 1.4, -r / 1.4, r * 1.4, r * 1.4);
      ctx.restore();
      if (requires && ev.burn && ev.burn.burn_time_s != null) {
        const bx = this._xFor(ev.burn.burn_time_s);
        ctx.fillStyle = 'rgba(157, 123, 255, 0.9)';
        ctx.beginPath();
        ctx.moveTo(bx, y - 10);
        ctx.lineTo(bx + 3.5, y - 4);
        ctx.lineTo(bx - 3.5, y - 4);
        ctx.closePath();
        ctx.fill();
      }
    }

    // Selected event vertical marker
    if (this.selectedTca != null) {
      const sx = this._xFor(this.selectedTca);
      const grad = ctx.createLinearGradient(sx, top, sx, bottom);
      grad.addColorStop(0, 'rgba(255,181,71,0)');
      grad.addColorStop(0.2, 'rgba(255,181,71,0.55)');
      grad.addColorStop(1, 'rgba(255,181,71,0.08)');
      ctx.strokeStyle = grad;
      ctx.lineWidth = 1;
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(sx + 0.5, top);
      ctx.lineTo(sx + 0.5, bottom);
      ctx.stroke();
      ctx.setLineDash([]);
    }

    // Playhead
    const px = this._xFor(this.currentT);
    const glow = ctx.createLinearGradient(px - 12, 0, px + 12, 0);
    glow.addColorStop(0, 'rgba(77,227,255,0)');
    glow.addColorStop(0.5, 'rgba(77,227,255,0.22)');
    glow.addColorStop(1, 'rgba(77,227,255,0)');
    ctx.fillStyle = glow;
    ctx.fillRect(px - 12, top, 24, bottom - top);
    ctx.strokeStyle = '#4de3ff';
    ctx.lineWidth = 1.5;
    ctx.shadowColor = '#4de3ff';
    ctx.shadowBlur = 8;
    ctx.beginPath();
    ctx.moveTo(px, top);
    ctx.lineTo(px, bottom);
    ctx.stroke();
    ctx.shadowBlur = 0;
    ctx.fillStyle = '#dffbff';
    ctx.beginPath();
    ctx.arc(px, top + 1, 4.2, 0, Math.PI * 2);
    ctx.fill();
    ctx.strokeStyle = '#4de3ff';
    ctx.lineWidth = 1.5;
    ctx.stroke();

    // Hover tooltip
    if (this.hoverEvent) {
      const ev = this.hoverEvent;
      const name1 = ev.object1?.name || '';
      const name2 = ev.object2?.name || '';
      const line1 = `${name1} × ${name2}`;
      const line2 = `Pc ${ev.pc != null ? Number(ev.pc).toExponential(2) : '—'} · miss ${(ev.miss_km * 1000).toFixed(0)} m`;
      ctx.font = '600 10px "Space Grotesk", sans-serif';
      const w1 = ctx.measureText(line1).width;
      ctx.font = '500 8.5px "JetBrains Mono", monospace';
      const w2 = ctx.measureText(line2).width;
      const bw = Math.min(330, Math.max(w1, w2) + 18);
      const bh = 36;
      let bx = this.hoverX + 12;
      if (bx + bw > w - 4) bx = this.hoverX - bw - 12;
      let by = Math.max(4, this.hoverY - bh - 10);
      ctx.fillStyle = 'rgba(4, 12, 25, 0.96)';
      ctx.strokeStyle = 'rgba(77,227,255,0.4)';
      ctx.lineWidth = 1;
      this._roundRect(ctx, bx, by, bw, bh, 7);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = '#eaf6ff';
      ctx.font = '600 10px "Space Grotesk", sans-serif';
      ctx.textBaseline = 'top';
      ctx.fillText(line1.length > 44 ? line1.slice(0, 43) + '…' : line1, bx + 9, by + 6);
      ctx.fillStyle = '#8fb4d6';
      ctx.font = '500 8.5px "JetBrains Mono", monospace';
      ctx.fillText(line2, bx + 9, by + 20);
    }
  }

  _roundRect(ctx, x, y, w, h, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }

  _eventAt(x, y) {
    const markers = this._markerPositions();
    let best = null;
    let bestD = 7;
    for (const m of markers) {
      const d = Math.hypot(m.x - x, m.y - y);
      if (d < bestD) {
        bestD = d;
        best = m.ev;
      }
    }
    return best;
  }

  _bind() {
    const getPos = (e) => {
      const r = this.canvas.getBoundingClientRect();
      return { x: e.clientX - r.left, y: e.clientY - r.top };
    };
    this.canvas.addEventListener('pointerdown', (e) => {
      const { x, y } = getPos(e);
      const ev = this._eventAt(x, y);
      this.markerCandidate = ev;
      this.dragging = true;
      this.dragMoved = false;
      this.downX = x;
      this.downY = y;
      this.canvas.setPointerCapture(e.pointerId);
      if (!ev) {
        this.onScrub(this._tFor(x));
      }
    });
    this.canvas.addEventListener('pointermove', (e) => {
      const { x, y } = getPos(e);
      if (this.dragging) {
        if (Math.hypot(x - this.downX, y - this.downY) > 4) this.dragMoved = true;
        if (this.dragMoved) {
          this.markerCandidate = null;
          this.onScrub(this._tFor(x));
        }
      } else {
        const ev = this._eventAt(x, y);
        this.hoverEvent = ev;
        this.hoverX = x;
        this.hoverY = y;
        this.canvas.style.cursor = ev ? 'pointer' : 'ew-resize';
        this.dirty = true;
      }
    });
    const up = (e) => {
      const { x, y } = getPos(e);
      if (this.dragging) {
        if (!this.dragMoved) {
          const ev = this.markerCandidate || this._eventAt(x, y);
          if (ev) this.onSelectEvent(ev.id);
          else this.onScrub(this._tFor(x));
        }
      }
      this.dragging = false;
      this.markerCandidate = null;
      try { this.canvas.releasePointerCapture(e.pointerId); } catch (_) {}
    };
    this.canvas.addEventListener('pointerup', up);
    this.canvas.addEventListener('pointercancel', up);
    this.canvas.addEventListener('pointerleave', () => {
      this.hoverEvent = null;
      this.dirty = true;
    });
  }
}
