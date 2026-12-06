// Starts Swagger UI on /docs. A file of its own, so the page needs no inline
// script and gets the same strict CSP as the others.
window.ui = SwaggerUIBundle({
  url: "/openapi.json",
  dom_id: "#swagger-ui",
  layout: "BaseLayout",
  deepLinking: true,
  presets: [SwaggerUIBundle.presets.apis],
  // No badge from validator.swagger.io: the page loads nothing from elsewhere.
  validatorUrl: null,
});
