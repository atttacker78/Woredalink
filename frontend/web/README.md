# WoredaLink Web Frontend

This is the plain HTML, CSS, and JavaScript interface served by FastAPI.

- `index.html`: page structure and forms
- `css/style.css`: layout and responsive styling
- `js/app.js`: API requests, dashboard data, and result rendering

Run the backend from the repository root:

```bash
uvicorn api.main:app --reload --host 127.0.0.1 --port 8000
```

Then open `http://127.0.0.1:8000`.

The browser interface currently uses `/health`, `/stats`, and `/resolve`. File matching and two-file comparison are deliberately marked as not connected until dedicated API endpoints are implemented.
