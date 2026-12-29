& {
  $ErrorActionPreference = 'Stop'
  $url = 'https://joju.invalid/api/v1/invoices'
  $key = Read-Host 'Joju API key' -AsSecureString
  $headers = @{}
  try {
    $headers.Authorization = 'Bearer ' + [Net.NetworkCredential]::new('', $key).Password
    $headers['Idempotency-Key'] = 'joju-example-1052'
    $options = @{
      Headers = $headers
      MaximumRedirection = 0
      UseBasicParsing = $true
    }
    $json = '{
  "customer": {
    "name": "Alpine AG",
    "address": "Marktgasse 5",
    "postal_code": "3011",
    "city": "Bern",
    "country": "CH"
  },
  "reference": "Order 1052",
  "terms": 30,
  "currency": "CHF",
  "items": [
    {"name": "Design", "quantity": "2", "unit": "hr",
     "price": "120.00", "tax": "8.1"}
  ]
}'

    $post = @{
      Method = 'Post'
      ContentType = 'application/json; charset=utf-8'
      Body = [Text.Encoding]::UTF8.GetBytes($json)
    }
    $draft = Invoke-RestMethod -Uri $url @options @post
    $headers.Remove('Idempotency-Key')
    $id = [int]$draft.id
    Invoke-RestMethod -Uri "$url/$id" @options
    Invoke-WebRequest -Uri "$url/$id/pdf" @options -OutFile "invoice-$id.pdf"
  } finally {
    $headers.Clear()
    $key.Dispose()
  }
}
