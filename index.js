// Importamos diferentes librerias
const express = require("express");
const app = express();
const supabaseClient = require("./supabase.js");
const port = 5000;
const path = require("path");
// Ruta principal
app.get("/", (req, res) => {
  res.sendFile(path.join(__dirname, "/index.html"));
});
// Api para los usuarios
app.get("/api/usuarios", (req, res) => {
  console.log("Peticion recibida hacia supabase!")
  const { data, error } = supabaseClient.from("usuarios").select("*");
  // Mostrara una pagina en json
  res.json(data);
});
// Escuchador de puerto (es necesario tenerlo) XD

app.listen(port, () => {
  console.log(`Servidor escuchando en el puerto: ${port}`);
});
