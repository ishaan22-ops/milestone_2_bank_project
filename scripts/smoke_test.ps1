$ErrorActionPreference = "Stop"
$gateway = "http://localhost:8000"

$register = @{email="smoke@example.com";password="StrongPass123!";role="CUSTOMER"}|ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "$gateway/auth/register" -ContentType application/json -Body $register | Out-Null
$loginBody = @{email="smoke@example.com";password="StrongPass123!"}|ConvertTo-Json
$login = Invoke-RestMethod -Method Post -Uri "$gateway/auth/login" -ContentType application/json -Body $loginBody
$headers = @{Authorization="Bearer $($login.access_token)"}

Invoke-RestMethod -Method Post -Uri "$gateway/customers" -Headers $headers -ContentType application/json -Body '{"full_name":"Smoke Customer","kyc_status":"VERIFIED"}' | Out-Null
$account = Invoke-RestMethod -Method Post -Uri "$gateway/accounts" -Headers $headers -ContentType application/json -Body '{"account_type":"SAVINGS"}'
Invoke-RestMethod -Method Post -Uri "$gateway/transactions/deposit" -Headers $headers -ContentType application/json -Body (@{account_id=$account.id;amount=1000}|ConvertTo-Json) | Out-Null
Invoke-RestMethod -Method Get -Uri "$gateway/transactions/accounts/$($account.id)/statement" -Headers $headers | ConvertTo-Json

$health = Invoke-RestMethod -Method Get -Uri "$gateway/health"
$health | ConvertTo-Json
