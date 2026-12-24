// Decorative line drawing. The construction lines do not encode query data.
function Wheel({ x }: { x: number }) {
  return (
    <g transform={`translate(${x},110)`}>
      <circle r="28" fill="white" strokeWidth="2" />
      <circle r="24" strokeDasharray="1 2" />
      <circle r="20" fill="#edf4ff" />
      {[0, 72, 144, 216, 288].map((angle) => (
        <path
          key={angle}
          transform={`rotate(${angle})`}
          d="M-4 -4L-7 -18L-2 -12L4 -19L2 -4"
        />
      ))}
      <circle r="5" fill="white" />
      <circle r="2" fill="currentColor" />
    </g>
  );
}

export function VehicleSketch() {
  return (
    <svg
      className="vehicle-sketch"
      aria-hidden="true"
      viewBox="0 0 430 166"
      stroke="currentColor"
      fill="none"
      strokeLinejoin="round"
      strokeLinecap="round"
    >
      <defs>
        <pattern
          id="draft-grid"
          width="16"
          height="16"
          patternUnits="userSpaceOnUse"
        >
          <circle cx="1" cy="1" r=".85" fill="currentColor" stroke="none" />
        </pattern>
      </defs>
      <g opacity=".24">
        <path fill="url(#draft-grid)" stroke="none" d="M1 1h428v148H1z" />
        <path d="M10 138H424M22 110H410M40 62H397M123 27H306M102 41V155M329 37V155M39 83V145M390 60V145" />
        <path strokeDasharray="4 5" d="M17 93H404M211 10V142M45 125H399" />
        <path d="M102 150H329m-232 4 10-8m217 8 10-8" />
      </g>
      <g strokeWidth="1.65">
        <path
          fill="#f5f9ff"
          d="M70 119L38 115Q32 110 38 99L42 86Q51 75 121 64L171 36Q187 26 219 27Q259 26 280 35L345 61L384 66L381 73L387 80V95L393 99L388 112L362 118Q362 77 329 77Q296 77 296 119H135Q135 77 102 77Q69 77 70 119Z"
        />
        <path
          fill="#e4efff"
          d="M133 63L177 39Q196 29 240 33Q270 34 285 44L309 59Z"
        />
        <path d="M217 33L208 61H216L221 33M265 37L282 59H287L271 39M136 114H294M42 88L70 82L58 92L41 94M386 85L368 83L355 73H381" />
      </g>
      <path d="M133 63Q125 77 143 112H269L297 74L309 59M211 62Q205 80 212 112M74 78L347 68L378 70M141 106L285 92L269 108H143M52 79L98 71L122 66M36 108L54 106L62 99L39 101M363 106L391 103M364 111L389 109M311 57L332 60L284 41ZM190 73h12v3h-12ZM270 71h12v3h-12Z" />
      <path fill="white" d="M138 65L144 54Q160 50 159 61L149 64Z" />
      <Wheel x={102} />
      <Wheel x={329} />
    </svg>
  );
}
