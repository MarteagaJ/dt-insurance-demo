# syntax=docker/dockerfile:1

# ---- build -------------------------------------------------------------------
FROM mcr.microsoft.com/dotnet/sdk:8.0 AS build
WORKDIR /src
COPY FraudDetectionService.csproj ./
RUN dotnet restore FraudDetectionService.csproj
COPY . .
RUN dotnet publish FraudDetectionService.csproj -c Release -o /app/publish --no-restore /p:UseAppHost=false

# ---- runtime -----------------------------------------------------------------
FROM mcr.microsoft.com/dotnet/aspnet:8.0
WORKDIR /app
COPY --from=build /app/publish .

ARG APP_VERSION=dev
# ASPNETCORE_HTTP_PORTS (8080 in the base image) is cleared so ASPNETCORE_URLS alone decides the port.
ENV ASPNETCORE_URLS=http://+:8230 \
    ASPNETCORE_HTTP_PORTS="" \
    APP_VERSION=${APP_VERSION} \
    LOG_FORMAT=json \
    DOTNET_CLI_TELEMETRY_OPTOUT=1

EXPOSE 8230
# Non-root user that ships with the .NET 8 images (UID 1654).
USER app
ENTRYPOINT ["dotnet", "FraudDetectionService.dll"]
