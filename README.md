## Apnaklub Mobile App

Apnaclub app

#### Setup

The app ships Server Scripts as fixtures, such as "Sales Order Tax Table", which runs on every save of a
Sales Order. Frappe v16 runs Server Scripts only when the bench allows them, so enable them on the bench
before the site is used:

```bash
bench set-config -g server_script_enabled 1
```

Without it, saving a Sales Order fails with "Server Scripts are disabled".

#### License

MIT