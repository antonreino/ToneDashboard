import Foundation
import Combine
import Security
import WebKit

@MainActor final class DashboardSession: ObservableObject {
    @Published var baseURLString: String
    @Published var username: String
    @Published var password: String
    @Published var lastError: String?
    @Published var isLoadingCredentials = false
    @Published var isSavingCredentials = false
    @Published var connectionID = UUID()
    @Published var reload = 0
    @Published var suspend = 0
    private let defaults: UserDefaults
    init(defaults: UserDefaults = .standard, passwordLoader: ((String) -> String)? = nil, credentialLoader: (String) -> String = KeychainStore.password, credentialSaver: (String,String) -> OSStatus = { KeychainStore.savePassword($0,account:$1) }, asyncKeychainAccess: Bool = false) {
        self.defaults = defaults
        baseURLString = defaults.string(forKey: "baseURL") ?? ""
        let savedUser = defaults.string(forKey: "username") ?? ""
        username = savedUser
        password = ""
        if let passwordLoader { password = passwordLoader(savedUser) }
        else if let url = URL(string:baseURLString), DashboardOrigin.valid(url), !savedUser.isEmpty {
            let key = Self.accountKey(url:url,user:savedUser)
            if asyncKeychainAccess {
                // Keychain may wait for user authorization. Keep that wait off the UI thread.
                let legacy = defaults.string(forKey:"legacyCredentialAccount")
                let shouldTryLegacy = legacy == nil || legacy == key
                if shouldTryLegacy { defaults.set(key,forKey:"legacyCredentialAccount") }
                isLoadingCredentials = true
                Task { [weak self] in
                    let loaded = await Task.detached(priority:.userInitiated) {
                        let current = KeychainStore.password(account:key)
                        guard current.isEmpty, shouldTryLegacy else { return current }
                        let old = KeychainStore.password(account:savedUser)
                        if !old.isEmpty, KeychainStore.savePassword(old,account:key) == errSecSuccess { return old }
                        return ""
                    }.value
                    self?.password = loaded
                    self?.isLoadingCredentials = false
                }
            } else {
                password = credentialLoader(key)
                if password.isEmpty {
                    // Bind the legacy credential to its existing configured origin exactly once.
                    let legacy = defaults.string(forKey:"legacyCredentialAccount")
                    if legacy == nil || legacy == key {
                        defaults.set(key,forKey:"legacyCredentialAccount")
                        let old = credentialLoader(savedUser)
                        if !old.isEmpty, credentialSaver(old,key) == errSecSuccess { password = old }
                    }
                }
            }
        }
        if defaults.string(forKey:"legacyWebAccount") == nil, let url = URL(string:baseURLString), DashboardOrigin.valid(url), !username.isEmpty {
            defaults.set(Self.accountKey(url:url,user:username),forKey:"legacyWebAccount")
        }
    }
    var baseURL: URL? {
        guard let url = URL(string: baseURLString), DashboardOrigin.valid(url) else { return nil }
        return url
    }
    static func accountKey(url: URL,user: String) -> String { "\(url.host!.lowercased()):\(url.port ?? 443)|\(user)" }
    var usesLegacyWebStore: Bool {
        guard let url = baseURL else { return false }
        return defaults.string(forKey:"legacyWebAccount") == Self.accountKey(url:url,user:username)
    }
    var websiteDataStore: WKWebsiteDataStore {
        if usesLegacyWebStore { return .default() }
        guard let url = baseURL else { return .nonPersistent() }
        let key = "webStore." + Self.accountKey(url:url,user:username)
        let identifier = defaults.string(forKey:key).flatMap(UUID.init(uuidString:)) ?? UUID()
        defaults.set(identifier.uuidString,forKey:key)
        return WKWebsiteDataStore(forIdentifier:identifier)
    }
    var configured: Bool { baseURL != nil && !username.isEmpty && !password.isEmpty }
    func save(base: String, user: String, secret: String) async -> Bool {
        let base = base.trimmingCharacters(in: .whitespacesAndNewlines)
        let user = user.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let url = URL(string: base), DashboardOrigin.valid(url), !user.isEmpty, !secret.isEmpty else {
            lastError = "Introduce una URL HTTPS válida, usuario y contraseña."; return false
        }
        isSavingCredentials = true
        defer { isSavingCredentials = false }
        let key = Self.accountKey(url:url,user:user)
        let status = await Task.detached(priority:.userInitiated) {
            KeychainStore.savePassword(secret,account:key)
        }.value
        guard status == errSecSuccess else {
            lastError = "No se pudo guardar la contraseña en el llavero."; return false
        }
        defaults.set(base, forKey: "baseURL"); defaults.set(user, forKey: "username")
        baseURLString = base; username = user; password = secret; lastError = nil
        connectionID = UUID()
        return true
    }
}
