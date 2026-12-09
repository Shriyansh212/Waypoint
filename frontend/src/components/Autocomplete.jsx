import { useEffect, useId, useRef, useState } from "react";
import { useDebounced } from "../hooks/useDebounced";
import { Spinner } from "./ui";

/**
 * A type-ahead box. `search(text, signal)` returns [{ title, subtitle, lat, lon }].
 * Typing clears the current selection (onSelect(null)) so a stale city is never submitted.
 */
export default function Autocomplete({
  label,
  placeholder,
  search,
  onSelect,
  selected = null,
  clearOnSelect = false,
  disabled = false,
  hint,
  searchKey = "",
}) {
  const id = useId();
  const [text, setText] = useState(selected?.title ?? "");
  const [options, setOptions] = useState([]);
  const [status, setStatus] = useState("idle"); // idle | loading | error | done
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const debounced = useDebounced(text, 250);
  const box = useRef(null);

  const query = debounced.trim();
  const shouldSearch = query.length >= 2 && !selected && !disabled;

  useEffect(() => {
    if (!shouldSearch) return;
    const controller = new AbortController();
    let current = true;
    Promise.resolve().then(() => {
      if (current) setStatus("loading");
    });
    search(query, controller.signal)
      .then((results) => {
        if (!current) return;
        setOptions(results);
        setStatus("done");
        setActive(-1);
      })
      .catch((err) => {
        if (err.name === "AbortError" || !current) return;
        setStatus("error");
      });
    return () => {
      current = false;
      controller.abort();
    };
    // searchKey lets a parent re-run the search when something the search depends on changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query, shouldSearch, searchKey]);

  useEffect(() => {
    const onClick = (e) => {
      if (box.current && !box.current.contains(e.target)) setOpen(false);
    };
    document.addEventListener("mousedown", onClick);
    return () => document.removeEventListener("mousedown", onClick);
  }, []);

  const pick = (option) => {
    onSelect(option);
    setOpen(false);
    setOptions([]);
    setStatus("idle");
    setText(clearOnSelect ? "" : option.title);
  };

  const onKeyDown = (e) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setOpen(true);
      setActive((i) => Math.min(i + 1, options.length - 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActive((i) => Math.max(i - 1, 0));
    } else if (e.key === "Enter" && open && options[active]) {
      e.preventDefault();
      pick(options[active]);
    } else if (e.key === "Escape") {
      setOpen(false);
    }
  };

  const listId = `${id}-list`;
  const visible = shouldSearch ? status : "idle";
  const showList = open && shouldSearch && text.trim().length >= 2;

  return (
    <div ref={box} className="relative">
      <label htmlFor={id} className="block text-sm font-medium text-slate-700">
        {label}
      </label>
      <div className="relative mt-1">
        <input
          id={id}
          type="text"
          role="combobox"
          aria-expanded={showList}
          aria-controls={listId}
          aria-autocomplete="list"
          autoComplete="off"
          disabled={disabled}
          value={text}
          placeholder={placeholder}
          onChange={(e) => {
            setText(e.target.value);
            setOpen(true);
            if (selected) onSelect(null);
          }}
          onFocus={() => setOpen(true)}
          onKeyDown={onKeyDown}
          className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-slate-900 placeholder:text-slate-400 focus:border-sky-500 focus:outline-none focus:ring-2 focus:ring-sky-200 disabled:bg-slate-100"
        />
        {visible === "loading" && (
          <span className="absolute right-3 top-2.5">
            <Spinner className="size-4" />
          </span>
        )}
      </div>
      {hint && <p className="mt-1 text-xs text-slate-500">{hint}</p>}
      {showList && (
        <ul
          id={listId}
          role="listbox"
          className="absolute z-20 mt-1 max-h-64 w-full overflow-auto rounded-lg border border-slate-200 bg-white py-1 shadow-lg"
        >
          {visible === "error" && (
            <li className="px-3 py-2 text-sm text-red-700">
              Search is unavailable right now. Try again in a moment.
            </li>
          )}
          {visible === "loading" && options.length === 0 && (
            <li className="px-3 py-2 text-sm text-slate-500">Searching…</li>
          )}
          {visible === "done" && options.length === 0 && (
            <li className="px-3 py-2 text-sm text-slate-500">No matches for “{query}”.</li>
          )}
          {options.map((option, i) => (
            <li
              key={`${option.lat},${option.lon},${option.title}`}
              role="option"
              aria-selected={i === active}
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => pick(option)}
              onMouseEnter={() => setActive(i)}
              className={`cursor-pointer px-3 py-2 ${i === active ? "bg-sky-50" : ""}`}
            >
              <div className="text-sm font-medium text-slate-900">{option.title}</div>
              {option.subtitle && <div className="text-xs text-slate-500">{option.subtitle}</div>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
