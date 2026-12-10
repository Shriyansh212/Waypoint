import L from "leaflet";
import "leaflet/dist/leaflet.css";
import { useEffect, useRef } from "react";
import { MapContainer, Marker, Polyline, Popup, TileLayer, useMap } from "react-leaflet";

const OSM_TILES = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
// OpenStreetMap's tile policy requires this credit, with the link to the licence page.
const OSM_ATTRIBUTION =
  '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">OpenStreetMap</a> contributors';

function badge(label, { active = false, hotel = false } = {}) {
  const colour = hotel ? "bg-slate-800" : active ? "bg-amber-500" : "bg-sky-600";
  return L.divIcon({
    className: "",
    html: `<div class="grid size-7 place-items-center rounded-full border-2 border-white text-xs font-bold text-white shadow ${colour}">${label}</div>`,
    iconSize: [28, 28],
    iconAnchor: [14, 14],
    popupAnchor: [0, -14],
  });
}

// Fits the view to the day, but only when the day's content changes (fitKey). Re-fitting on
// every render would undo the visitor's zoom and pan each time they select a stop.
function FitBounds({ points, fitKey }) {
  const map = useMap();
  const latest = useRef(points);
  useEffect(() => {
    latest.current = points; // effects run in order, so the fit below sees the current points
  });
  useEffect(() => {
    if (latest.current.length === 0) return;
    map.fitBounds(L.latLngBounds(latest.current), { padding: [32, 32], maxZoom: 15 });
  }, [map, fitKey]);
  return null;
}

/**
 * `stops`: [{ id, number, name, lat, lon }] for the selected day, in visiting order.
 * `route`: RouteGeometry from the API or null; without it a dashed straight line is drawn and
 * labelled, so nobody mistakes it for a road route.
 */
export default function TripMap({ hotel, stops, route, selectedId, onSelect }) {
  const stopPoints = stops.map((s) => [s.lat, s.lon]);
  const hotelPoint = hotel ? [hotel.lat, hotel.lon] : null;
  // Fit to the stops and the stay, not the whole road line: a road that detours would otherwise
  // zoom the map out until the numbered stops are small and bunched together.
  const fit = [...stopPoints, ...(hotelPoint ? [hotelPoint] : [])];
  const centre = fit[0] ?? [0, 0];
  const fitKey = `${stops.map((s) => s.id).join("|")}`;

  return (
    <div role="region" aria-label="Map of the day's stops; the same stops are listed beside it" className="relative overflow-hidden rounded-2xl border border-slate-200 shadow-sm">
      <MapContainer
        center={centre}
        zoom={13}
        scrollWheelZoom={false}
        className="h-[260px] w-full sm:h-[340px] lg:h-[calc(100vh-14rem)] lg:min-h-[420px]"
      >
        <TileLayer url={OSM_TILES} attribution={OSM_ATTRIBUTION} maxZoom={19} />
        <FitBounds points={fit} fitKey={fitKey} />
        {route?.coordinates?.length ? (
          <Polyline positions={route.coordinates} pathOptions={{ color: "#0284c7", weight: 4, opacity: 0.8 }} />
        ) : (
          stopPoints.length > 1 && (
            <Polyline
              positions={[...(hotelPoint ? [hotelPoint] : []), ...stopPoints, ...(hotelPoint ? [hotelPoint] : [])]}
              pathOptions={{ color: "#64748b", weight: 3, dashArray: "6 8" }}
            />
          )
        )}
        {hotel && (
          <Marker position={hotelPoint} icon={badge("H", { hotel: true })}>
            <Popup>{hotel.name} (your stay)</Popup>
          </Marker>
        )}
        {stops.map((s) => (
          <Marker
            key={s.id}
            position={[s.lat, s.lon]}
            icon={badge(String(s.number), { active: s.id === selectedId })}
            eventHandlers={{ click: () => onSelect(s.id) }}
          >
            <Popup>
              {s.number}. {s.name}
            </Popup>
          </Marker>
        ))}
      </MapContainer>
      {stops.length > 0 && !route?.coordinates?.length && (
        <p className="absolute bottom-6 left-2 z-[500] rounded bg-white/90 px-2 py-1 text-xs text-slate-700 shadow">
          Road route unavailable for this day. The dashed line is a straight-line guide.
        </p>
      )}
    </div>
  );
}
