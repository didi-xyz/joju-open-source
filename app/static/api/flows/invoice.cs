// Joju sandbox · .NET 8+ console · save as Program.cs
#nullable enable
using System;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading.Tasks;

public static class InvoiceFlow
{
    public static async Task Main()
    {
        const string root = "https://joju.invalid/api/sandbox";
        const string workspace = root + "/workspace/v1";
        const string order = "sandbox-order-1042";
        using var http = new HttpClient(new HttpClientHandler { AllowAutoRedirect = false })
            { Timeout = TimeSpan.FromSeconds(30) };

        async Task<JsonNode> Call(string method, string path, object? data = null, string? key = null)
        {
            var url = (path == "/sessions" ? root : workspace) + path;
            using var request = new HttpRequestMessage(new HttpMethod(method), url);
            if (data != null)
                request.Content = new StringContent(JsonSerializer.Serialize(data), Encoding.UTF8, "application/json");
            if (key != null) request.Headers.Add("Idempotency-Key", key);
            using var response = await http.SendAsync(request);
            response.EnsureSuccessStatusCode();
            return JsonNode.Parse(await response.Content.ReadAsStringAsync())!;
        }

        var start = await Call("POST", "/sessions", new {});
        http.DefaultRequestHeaders.Authorization = new AuthenticationHeaderValue("Bearer", (string)start["token"]!);
        try
        {
            var customers = await Call("GET", "/customers?search=Alpine%20AG");
            var products = await Call("GET", "/products?search=Design");
            if (customers.AsArray().Count != 1 || products.AsArray().Count != 1)
                throw new Exception("Expected one match");
            var customer = customers[0]!;
            var product = products[0]!;
            var draft = await Call("POST", "/invoices", new {client_id = order, customer_id = customer["id"]}, order + "-draft");
            var path = "/invoices/" + draft["id"];
            var line = new {product_id = product["id"], name = product["name"], quantity = "2",
                            price = product["price"], tax = product["tax"]};
            var edited = await Call("PUT", path, new {version = draft["version"], items = new[] {line}});
            var issued = await Call("POST", path + "/issue", new {version = edited["version"]}, order + "-issue");
            var pdf = await http.GetByteArrayAsync(workspace + path + "/pdf");
            if (Encoding.ASCII.GetString(pdf, 0, 5) != "%PDF-") throw new Exception("Invalid PDF");
            Console.WriteLine(issued["number"] + " " + pdf.Length + " PDF bytes");

            var mail = await Call("GET", path + "/delivery");
            var options = new {version = mail["version"], last_delivery_id = mail["last_delivery_id"],
                               recipient = customer["email"], sender = mail["sender"], link = false};
            var preview = await Call("POST", path + "/delivery/preview", options);
            if (preview["attachments"]!.AsArray().Count == 0 || (string?)preview["recipient"] != (string?)customer["email"])
                throw new Exception("Check preview");
            var sent = await Call("POST", path + "/delivery", options, order + "-mail");
            if ((string?)sent["status"] != "accepted") throw new Exception("Check delivery history");

            // Simulate a separate bank confirmation.
            var current = await Call("GET", path);
            var paid = await Call("POST", path + "/payments", new {
                version = current["version"], amount = current["totals"]!["balance"],
                currency = current["currency"], reference = order
            }, order + "-payment");
            if ((string?)paid["payment_state"] != "paid") throw new Exception("Check the outstanding balance");
            Console.WriteLine("Sandbox: accepted, paid");
        }
        finally
        {
            using var end = await http.DeleteAsync(root + "/sessions");
            end.EnsureSuccessStatusCode();
        }
    }
}
